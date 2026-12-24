"""An agent that learns from look-ahead in the simulator instead of from DQN.

Why it exists. A DQN started from the priced-follow rule got worse as it
trained: the differences between good actions are a few hundredths of a cost
unit per window, smaller than the error in its value estimates. In the
simulator those differences can be measured instead of bootstrapped. For a
state, try every applicable action, follow a fixed rule for the remaining
windows of a short look-ahead, and record how much cost each action saved
against doing nothing (:func:`lookahead_savings`). A network is then fitted to
those savings. Repeated with the fitted policy visiting the states, this is the
AggreVaTe scheme (Ross and Bagnell, 2014): the rule that plays the look-ahead
stays fixed, so it is not policy iteration.

One small network scores every action. It sees features of that action
(:class:`ActionFeatures`), so what it learns about one shard and region applies
to all of them. The flat 703-input network has to learn each separately.

What is used where: the look-ahead reads future windows, so it is available in
training only. The policy sees the window just finished and the one before it,
like the hand-written rules, and scores actions with the cost model on that
demand, as :class:`~fragalloc.policies.CostAwarePolicy` does.

Weights are plain numpy arrays in an ``.npz``, so acting needs no torch.
"""

from __future__ import annotations

import copy
from pathlib import Path

import numpy as np

from fragalloc.actions import ActionKind
from fragalloc.batch import Demand, DemandCache, Placements, commit_table, play
from fragalloc.config import FragAllocConfig
from fragalloc.env import observe
from fragalloc.forecast import TREND_LAG, forecast
from fragalloc.observation import ObservationEncoder
from fragalloc.reward import reward
from fragalloc.simulator import ClusterSimulator

#: The network learns a correction to this multiple of the one-window saving.
PRIOR_SCALE = 3.0
#: Added to a tie so that doing nothing wins it.
TIE = 1e-6
#: Windows back at which the adaptive agent also prices each move. How the
#: price of a move changed over these is how it can tell slow drift from fast.
LAGS = (0, 2, 4, 8, 16)
#: Forecast windows after which the planning agent reads off what a move saved.
PLAN = (1, 4, 12)


def _cost(cfg: FragAllocConfig, latency_ms: float, bytes_moved: float, imbalance: float) -> float:
    """The objective for one window: the reward's negative, without penalties."""
    return -reward(cfg, mean_latency_ms=latency_ms, bytes_moved=bytes_moved,
                   load_imbalance=imbalance, applied=True, is_noop=False)


def _shift(a, b) -> float:
    """Share of demand that changed cell or region between two windows (0 to 1)."""
    x, y = a.reads + a.writes, b.reads + b.writes
    return float(np.abs(x / x.sum() - y / y.sum()).sum() / 2)


def plan_horizon(shift: float) -> float:
    """Windows the rule in the plan counts a saving for, from the demand shift over
    eight windows. Close to the horizons the training labels use, 16 at slow
    drift down to about 1 at fast, without being told the volatility."""
    return float(np.clip(1.7 / max(shift, 1e-6) ** 2, 1.0, 16.0))


class ActionFeatures:
    """One row of features per applicable action, no-op last.

    With ``lags`` the row also holds what the move would have saved per window
    at each lag, its movement charge, the migration weight, and how far demand
    has shifted. Volatility itself is never given: a deployed policy cannot
    read it.

    With ``plan`` each action is also played forward on a forecast made from
    past windows (:mod:`fragalloc.forecast`), the rule acting after it as in the
    training labels, and the row holds what it saved after each count of windows.
    """

    def __init__(self, cfg: FragAllocConfig, topology, lags: tuple[int, ...] = (),
                 plan: tuple[int, ...] = ()) -> None:
        self.plan = tuple(int(k) for k in plan)
        self.lags = tuple(int(k) for k in lags)
        self.encoder = ObservationEncoder(cfg, topology)
        self.shape = (cfg.catalog.max_fragments, cfg.n_regions)
        self.table, self._cache = commit_table(topology.rtt, cfg.cost), None

    def __call__(self, sim) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """``(action indices, one-window saving, features)``."""
        space, catalog, window, n_reg = sim.action_space, sim.catalog, sim.last.window, self.shape[1]
        obs, layout = observe(self.encoder, sim), self.encoder.layout
        per_region = [obs[layout[k]].reshape(self.shape) for k in
                      ("read_demand", "write_demand", "txn_demand", "replicas", "primary")]
        size = obs[layout["fragment_size"]]
        cluster = np.concatenate([obs[layout["region_ops"]], obs[layout["region_storage"]],
                                  obs[layout["churn"]][:3], obs[layout["scalars"]]])
        n_shard = 5 * n_reg + 1

        def shard(f: int) -> np.ndarray:
            if not 0 <= f < catalog.n_fragments:
                return np.zeros(n_shard)
            return np.concatenate([*(p[f] for p in per_region), [size[f] * 6]])

        # A shard, and what its two neighbours in key order look like.
        near = slice(2 * n_reg, n_shard)
        shards = [np.concatenate([shard(f), shard(f - 1)[near], shard(f + 1)[near]])
                  for f in range(catalog.n_fragments)]

        t, weights = sim.window_index, sim.cfg.reward
        if self._cache is None or self._cache.generator is not sim.generator:
            self._cache = DemandCache(sim.generator)
        self._cache.put(t, window)
        demands = [self._cache(max(0, t - k)) for k in self.lags]
        now, before = self._cache(t), self._cache(max(0, t - 1))
        rtt = sim.topology.rtt / sim.topology.rtt.max()

        actions = np.flatnonzero(space.applicable_mask(catalog))
        decoded = [space.decode(int(i)) for i in actions]
        kinds = np.array([a.kind for a in decoded])
        shard_of = np.array([a.fragment or 0 for a in decoded])
        to = np.array([a.region or 0 for a in decoded])
        n, split = len(actions), kinds == ActionKind.SPLIT
        moves = ~split & (kinds != ActionKind.NOOP)

        # Cost of the last two windows had each action already been taken. The
        # no-op is priced with the rest, so it is what the others save against.
        batch = Placements(sim.cfg, sim.topology, sim.generator, catalog, n, self.table)
        moved = batch.apply(space, actions)
        noop = int(np.flatnonzero(actions == space.noop_index)[0])
        saving = np.stack([c[noop] - c for c in (batch.cost(d, moved) for d in (now, before))])
        saving[:, ~moves] = 0.0        # a split alone changes no latency

        # What a move saves per window, whole shards first, then the halves of
        # each. A split's worth is what its halves could each gain over the whole.
        lo, hi = catalog.boundaries[:-1], catalog.boundaries[1:]
        mid = lo + (hi - lo) // 2

        def gain(d, a, b) -> np.ndarray:
            ms = (d.single[b] - d.single[a]) @ sim.topology.rtt / d.total
            here = np.take_along_axis(ms, catalog.primary[:, None], axis=1)
            return weights.w_latency * (here - ms) / weights.latency_scale_ms

        def worth(d, priced: bool) -> np.ndarray:
            def net(a, b):
                size = sim.cfg.catalog.dataset_bytes * (b - a) / catalog.n_cells
                paid = np.where(catalog.replicas, 0.0, batch.charge(size)[:, None]) if priced else 0.0
                return gain(d, a, b) - paid
            whole, halves = net(lo, hi), net(lo, mid).max(axis=1) + net(mid, hi).max(axis=1)
            return np.where(split, (halves - whole.max(axis=1))[shard_of],
                            np.where(moves, whole[shard_of, to], 0.0))

        some = kinds != ActionKind.NOOP
        columns = [20 * saving.T, 20 * worth(now, True)[:, None], np.eye(4)[kinds],
                   np.eye(n_reg)[to] * moves[:, None], rtt[to] * moves[:, None],
                   np.array(shards)[shard_of] * some[:, None], np.tile(cluster, (n, 1))]
        if self.plan:
            columns.append(20 * self._planned(sim, actions, noop) / np.array(self.plan))
        if self.lags:
            past = [sim.generator.window(max(0, t - k)) for k in self.lags[1:]]
            columns += [np.stack([20 * worth(d, False) for d in demands], axis=1),
                        weights.w_migration * moved[:, None]
                        / (sim.cfg.catalog.dataset_bytes * weights.migration_scale_fraction),
                        np.tile([weights.w_migration, *(_shift(window, w) for w in past)], (n, 1))]
        return actions, saving[0].astype(np.float32), np.hstack(columns).astype(np.float32)

    def _planned(self, sim, actions: np.ndarray, noop: int) -> np.ndarray:
        """``(A, len(plan))`` forecast saving of each action against doing nothing."""
        t, window = sim.window_index, sim.last.window
        ahead = forecast(window, sim.generator.window(max(0, t - TREND_LAG)), max(self.plan))
        batch = Placements(sim.cfg, sim.topology, sim.generator, sim.catalog, len(actions),
                           self.table)
        shift = _shift(window, sim.generator.window(max(0, t - 8)))
        costs = play(batch, sim.action_space, actions,
                     [Demand(w, sim.generator) for w in ahead], plan_horizon(shift))
        costs = costs[np.array(self.plan) - 1]
        return (costs[:, [noop]] - costs).T

def fork(sim: ClusterSimulator) -> ClusterSimulator:
    """A copy that can be stepped without touching ``sim``. The workload is shared."""
    out = copy.copy(sim)
    out.catalog = copy.deepcopy(sim.catalog)
    return out


def lookahead_savings(sim: ClusterSimulator, actions: np.ndarray, windows: int,
                      horizon: float = 1.0, cache: DemandCache | None = None) -> np.ndarray:
    """Cost each action saves against doing nothing, over ``windows`` windows.

    After the action, the priced-follow rule plays the rest at ``horizon``. Reads the true
    future demand: for training labels only, never for acting.
    """
    left = sim.cfg.episode.windows_per_episode - sim.last.step_index
    cache = DemandCache(sim.generator) if cache is None else cache
    batch = Placements(sim.cfg, sim.topology, sim.generator, sim.catalog, len(actions))
    totals = play(batch, sim.action_space, actions,
                  [cache(sim.window_index + h) for h in range(1, min(windows, left) + 1)], horizon)[-1]
    return (totals[list(actions).index(sim.action_space.noop_index)] - totals).astype(np.float32)


class LookaheadPolicy:
    """Mean of a few networks, plus a margin that data movement must clear.

    The margin is the least predicted saving for which a shard is copied or
    split. Without it the policy takes the largest of about a hundred noisy
    predictions and moves data for savings that are not there. It is chosen on
    validation seeds and saved with the weights.

    ``margin_per_shift`` adds to it in proportion to how far demand has moved
    over the last eight windows (:func:`_shift`, 0 to 1), so an agent with lags
    asks for more before it moves data when demand is less steady.
    """

    def __init__(self, networks: list[dict[str, np.ndarray]], margin: float,
                 allow_split: bool = True, lags: tuple[int, ...] = (),
                 margin_per_shift: float = 0.0, plan: tuple[int, ...] = ()) -> None:
        self.plan = tuple(int(k) for k in plan)
        self.margin_per_shift = float(margin_per_shift)
        #: The margin of a split as a multiple of a copy's, and the least gain
        #: for moving a lease. scripts/hill_climb.py tunes both.
        self.split_share, self.lease_margin = 1.0, 0.0
        self.networks, self.margin, self.allow_split = networks, float(margin), allow_split
        self.lags = tuple(int(k) for k in lags)
        self._features: ActionFeatures | None = None
        self._for = None

    @classmethod
    def load(cls, path: str | Path, *, margin: float | None = None,
             allow_split: bool = True) -> "LookaheadPolicy":
        with np.load(path, allow_pickle=False) as z:
            n = int(z["n_networks"])
            nets = [{k: z[f"{i}.{k}"] for k in ("mean", "std", "w0", "b0", "w1", "b1", "w2", "b2")}
                    for i in range(n)]
            policy = cls(nets, float(z["margin"]) if margin is None else margin, allow_split,
                       lags=tuple(z["lags"]) if "lags" in z else (),
                       plan=tuple(z["plan"]) if "plan" in z else (),
                       margin_per_shift=float(z["margin_per_shift"])
                       if "margin_per_shift" in z and margin is None else 0.0)
            for knob in ("split_share", "lease_margin"):
                if knob in z:
                    setattr(policy, knob, float(z[knob]))
            return policy

    def save(self, path: str | Path) -> None:
        np.savez_compressed(path, n_networks=len(self.networks), margin=self.margin,
                            split_share=self.split_share, lease_margin=self.lease_margin,
                            margin_per_shift=self.margin_per_shift,
                            lags=np.array(self.lags, int), plan=np.array(self.plan, int),
                            **{f"{i}.{k}": v for i, net in enumerate(self.networks)
                               for k, v in net.items()})

    def reset(self) -> None:
        return None

    def scores(self, savings: np.ndarray, rows: np.ndarray) -> np.ndarray:
        """Predicted saving of each action, before the margin."""
        out = np.zeros(len(rows), np.float32)
        for n in self.networks:
            x = (rows - n["mean"]) / n["std"]
            for i in (0, 1):
                x = np.maximum(x @ n[f"w{i}"].T + n[f"b{i}"], 0.0)
            out += (x @ n["w2"].T + n["b2"])[:, 0]
        return out / len(self.networks) + PRIOR_SCALE * savings

    def choose(self, space, actions: np.ndarray, savings: np.ndarray, rows: np.ndarray) -> int:
        q = self.scores(savings, rows) - TIE * (actions != space.noop_index)
        kinds = np.array([space.decode(int(a)).kind for a in actions])
        margin = self.margin
        if self.margin_per_shift:           # the row ends with one shift per lag after the first
            margin += self.margin_per_shift * float(rows[0, self.lags[1:].index(8) - len(self.lags) + 1])
        q = (q - margin * (kinds == ActionKind.MOVE_REPLICA_TO)
             - margin * self.split_share * (kinds == ActionKind.SPLIT)
             - self.lease_margin * (kinds == ActionKind.MOVE_LEASE))
        if not self.allow_split:
            q = np.where(kinds == ActionKind.SPLIT, -np.inf, q)
        return int(actions[q.argmax()])

    def act(self, sim) -> int:
        if self._for is not sim.topology:
            self._features, self._for = ActionFeatures(
                sim.cfg, sim.topology, self.lags, self.plan), sim.topology
        return self.choose(sim.action_space, *self._features(sim))
