"""Many placements priced at once, against the same window of demand.

Why it exists. Choosing one action prices about a hundred candidate placements,
and labelling one training state plays each of them forward for 24 windows. With
:func:`fragalloc.cost.evaluate` that is one Python call per placement and window,
and nearly all the time of deciding and of training went there.

How it works. Both terms of the objective are sums over shards, apart from the
commit rounds of a transaction, which depend only on *which* regions hold its
participants. So a window is reduced once to running totals over the keyspace
(:class:`Demand`), from which the demand of any run of cells is one subtraction,
and commit rounds are read from a table over sets of regions. The placements
become arrays with a leading axis, and one numpy expression prices them all.

``evaluate`` stays the reference: tests/test_batch.py holds this module to it.
It also reports percentiles and storage, which this module does not.
"""

from __future__ import annotations

import numpy as np

from fragalloc.actions import ActionKind
from fragalloc.config import CostConfig, FragAllocConfig
from fragalloc.topology import Topology

#: The commit table has ``2 ** regions`` rows.
MAX_REGIONS = 12


def commit_table(rtt: np.ndarray, cfg: CostConfig) -> np.ndarray:
    """``(2**R, R)`` commit time by set of participant regions and origin."""
    n = len(rtt)
    if n > MAX_REGIONS:
        raise ValueError(f"batched pricing supports at most {MAX_REGIONS} regions, got {n}")
    out = np.zeros((1 << n, n))
    if not cfg.two_phase_commit:
        return out
    for mask in range(1 << n):
        held = [r for r in range(n) if mask >> r & 1]
        if len(held) < 2:
            continue
        if cfg.commit == "gateway":
            out[mask] = rtt[:, held].max(axis=1)
        else:                      # reach the best coordinator, then two rounds from it
            out[mask] = (rtt[:, held] + 2.0 * rtt[np.ix_(held, held)].max(axis=1)).min(axis=1)
    return out


def _running(x: np.ndarray) -> np.ndarray:
    return np.concatenate([np.zeros((1, *x.shape[1:])), np.cumsum(x, axis=0)])


class Demand:
    """One window as running totals over the keyspace."""

    def __init__(self, window, generator) -> None:
        cells, is_write = generator.template_cells, generator.template_is_write
        txn, per = window.txn_counts, window.txn_counts.sum(axis=1)
        reads, writes = np.zeros_like(window.reads), np.zeros_like(window.writes)
        at_origin, modal = np.zeros_like(window.reads), txn.argmax(axis=1)
        for a in range(cells.shape[1]):
            w = is_write[:, a]
            np.add.at(reads, cells[~w, a], txn[~w])
            np.add.at(writes, cells[w, a], txn[w])
            np.add.at(at_origin, (cells[~w, a], modal[~w]), per[~w])
        self.single = _running(window.reads + window.writes)
        self.reads = _running(window.reads + reads)          # transaction members included
        self.writes = _running(window.writes + writes)
        self.read_load = _running(window.reads + at_origin)
        self.txn, self.total = txn, window.total_requests


class DemandCache:
    """Reduces each window of one workload once."""

    def __init__(self, generator) -> None:
        self.generator, self._seen = generator, {}

    def put(self, t: int, window) -> None:
        """Use ``window``, the one that was served, for index ``t``."""
        if t not in self._seen:
            self._seen[t] = Demand(window, self.generator)

    def __call__(self, t: int) -> Demand:
        if t not in self._seen:
            self._seen[t] = Demand(self.generator.window(t), self.generator)
        return self._seen[t]


class Placements:
    """``A`` placements side by side. Shards past a placement's last are empty."""

    def __init__(self, cfg: FragAllocConfig, topology: Topology, generator, catalog, n: int,
                 table: np.ndarray | None = None) -> None:
        self.cfg, self.rtt = cfg, topology.rtt
        self.table = commit_table(topology.rtt, cfg.cost) if table is None else table
        self.cells = generator.template_cells
        f = catalog.n_fragments
        self.bounds = np.full((n, f + 2), catalog.n_cells, dtype=np.int64)
        self.bounds[:, :f + 1] = catalog.boundaries
        self.primary = np.zeros((n, f + 1), dtype=np.int64)
        self.primary[:, :f] = catalog.primary
        self.replicas = np.zeros((n, f + 1, catalog.n_regions), dtype=bool)
        self.replicas[:, :f] = catalog.replicas
        self.replicas[:, f, :cfg.catalog.min_replicas] = True
        self._rows = np.arange(n)
        self._geometry()

    def _geometry(self) -> None:
        c = self.cfg.catalog
        self.sizes = c.dataset_bytes * np.diff(self.bounds, axis=1) / self.cfg.workload.n_cells
        # Shard of every transaction member: how many inner boundaries lie at or below its cell.
        inner = self.bounds[:, 1:-1]
        self.member = (self.cells[None, :, :, None] >= inner[:, None, None, :]).sum(axis=3)

    def apply(self, space, actions: np.ndarray) -> np.ndarray:
        """Apply ``actions[i]`` to placement ``i``; bytes each one moved.

        Same meaning as :meth:`ActionSpace.apply` for actions that are
        applicable. A placement can be split once, which is all a look-ahead needs.
        """
        kinds, shard, region = np.zeros((3, len(actions)), dtype=np.int64)
        for i, index in enumerate(actions):
            a = space.decode(int(index))
            kinds[i], shard[i], region[i] = a.kind, a.fragment or 0, a.region or 0
        lease = np.flatnonzero(kinds == ActionKind.MOVE_LEASE)
        self.primary[lease, shard[lease]] = region[lease]
        copied = np.flatnonzero(kinds == ActionKind.MOVE_REPLICA_TO)
        moved = np.zeros(len(actions))
        moved[copied] = self.copy_replica(copied, shard[copied], region[copied])
        for i in np.flatnonzero(kinds == ActionKind.SPLIT):
            f, b = shard[i], self.bounds[i]
            b[f + 2:] = b[f + 1:-1].copy()
            b[f + 1] = b[f] + (b[f + 2] - b[f]) // 2
            for x in (self.primary[i], self.replicas[i]):
                x[f + 1:] = x[f:-1].copy()
        if (kinds == ActionKind.SPLIT).any():
            self._geometry()
        return moved

    def copy_replica(self, rows, shard, region) -> np.ndarray:
        """Bring a replica to ``region`` and drop the farthest follower from it."""
        if not len(rows):
            return np.zeros(0)
        held = self.replicas[rows, shard].copy()
        i, p = np.arange(len(rows)), self.primary[rows, shard]
        held[i, p] = False
        donor = np.where(held, self.rtt[:, region].T, -np.inf).argmax(axis=1)
        alone = ~held.any(axis=1)                  # one replica: the primary itself moves
        donor = np.where(alone, p, donor)
        self.replicas[rows, shard, donor] = False
        self.replicas[rows, shard, region] = True
        self.primary[rows, shard] = np.where(alone, region, p)
        return self.sizes[rows, shard]

    def demand(self, running: np.ndarray) -> np.ndarray:
        """Totals per placement and shard."""
        at = running[self.bounds]
        return at[:, 1:] - at[:, :-1]

    def price(self, demand: Demand) -> tuple[np.ndarray, np.ndarray]:
        """``(mean latency in ms, load imbalance)`` of every placement."""
        c, rtt = self.cfg.cost, self.rtt
        reads, writes = self.demand(demand.reads), self.demand(demand.writes)
        to_leader = rtt.T[self.primary]                                    # (A, F, origin)
        if c.read_consistency == "primary_only":
            read_ms = to_leader
        else:
            reach = np.where(self.replicas[:, :, None, :], rtt, np.inf)
            read_ms, serving = reach.min(axis=3), reach.argmin(axis=3)
        ms = ((reads * read_ms).sum((1, 2)) + (writes * to_leader).sum((1, 2))
              + (writes.sum(axis=2) * self._ack_ms()).sum(axis=1))
        held = np.bitwise_or.reduce(
            1 << self.primary[self._rows[:, None, None], self.member], axis=2)
        ms += (self.table[held] * demand.txn).sum((1, 2))

        load = np.einsum("afr,af->ar", self.replicas, writes.sum(axis=2))
        read_load = self.demand(demand.read_load)
        if c.read_consistency == "primary_only":
            np.add.at(load, (self._rows[:, None], self.primary), read_load.sum(axis=2))
        else:
            np.add.at(load, (self._rows[:, None, None], serving), read_load)
        return ms / demand.total, load.std(axis=1) / load.mean(axis=1)

    def _ack_ms(self) -> np.ndarray:
        """``(A, F)`` wait for the followers a write needs."""
        ack = self.cfg.cost.write_ack
        followers = self.replicas.copy()
        np.put_along_axis(followers, self.primary[:, :, None], False, axis=2)
        n = followers.sum(axis=2)
        if ack == "primary":
            return np.zeros(self.primary.shape)
        acks = np.sort(np.where(followers, self.rtt[self.primary], np.inf), axis=2)
        need = n if ack == "all" else (n + 1) // 2
        waited = np.take_along_axis(acks, np.maximum(need - 1, 0)[:, :, None], axis=2)[:, :, 0]
        return np.where(need > 0, waited, 0.0)

    def cost(self, demand: Demand, moved: np.ndarray | float = 0.0) -> np.ndarray:
        """The objective for one window, as :func:`fragalloc.reward.reward` without penalties."""
        w = self.cfg.reward
        ms, imbalance = self.price(demand)
        return (w.w_latency * ms / w.latency_scale_ms + w.w_imbalance * imbalance
                + self.charge(moved))

    def charge(self, moved):
        w = self.cfg.reward
        return w.w_migration * moved / (self.cfg.catalog.dataset_bytes * w.migration_scale_fraction)

    def follow(self, demand: Demand, horizon: float) -> np.ndarray:
        """One move of the priced-follow rule in every placement; bytes moved."""
        w = self.cfg.reward
        ms = self.demand(demand.single) @ self.rtt / demand.total
        here = np.take_along_axis(ms, self.primary[:, :, None], axis=2)
        net = (horizon * w.w_latency * (here - ms) / w.latency_scale_ms
               - np.where(self.replicas, 0.0, self.charge(self.sizes)[:, :, None]))
        flat = net.reshape(len(net), -1)
        best = flat.argmax(axis=1)
        rows = np.flatnonzero(flat[self._rows, best] > 1e-9)
        shard, region = np.divmod(best[rows], net.shape[2])
        there = self.replicas[rows, shard, region]
        self.primary[rows[there], shard[there]] = region[there]
        moved = np.zeros(len(net))
        moved[rows[~there]] = self.copy_replica(rows[~there], shard[~there], region[~there])
        return moved


def play(placements: Placements, space, actions: np.ndarray, future: list[Demand],
         horizon: float) -> np.ndarray:
    """``(windows, A)`` running cost of each action, the rule acting after it."""
    moved, costs = placements.apply(space, actions), []
    for h, demand in enumerate(future):
        if h:
            moved = placements.follow(future[h - 1], horizon)
        costs.append(placements.cost(demand, moved))
    return np.cumsum(costs, axis=0)
