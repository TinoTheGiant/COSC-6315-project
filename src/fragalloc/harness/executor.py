"""Turn an agent action into CockroachDB statements, run them, and verify.

Steps 1, 3, 4 and 5 of the step protocol in docs/harness-architecture.md.

**One implementation of the action semantics.** The executor never decides for
itself what an action means. It applies the action to a copy of the intended
catalogue with the simulator's own ``ActionSpace.apply``, the function the
simulator steps with, and turns the difference between the catalogue before
and after into SQL. So which replica ``MOVE_REPLICA_TO`` evicts (the farthest
non-primary from the destination), when ``SPLIT`` is refused and where it cuts,
and when ``MOVE_LEASE`` is refused are the simulator's rules by construction,
not a restatement that could drift.

Translation, per ADR-0009 and the ``FragmentCatalog`` docstrings:

=================  =================================================================
``MOVE_LEASE``     ``ALTER RANGE r RELOCATE LEASE TO <store of region>``
``MOVE_REPLICA_TO`` ``ALTER RANGE r RELOCATE VOTERS FROM <evicted> TO <destination>``
``SPLIT``          ``ALTER TABLE t SPLIT AT VALUES (<first key of the midpoint cell>)``
``NOOP``           nothing
=================  =================================================================

Outcomes, never retried silently (design doc, step 3):

* ``applied``: every statement reported success;
* ``rejected``: the catalogue said the action applies, the database refused it;
* ``no-op``: the catalogue says the action changes nothing, so nothing is sent.

Whatever the outcome, the placement is then read back from the cluster
(step 4) and compared with what the outcome implies (step 5). The read-back,
not the intent, is what the step returns: on any divergence the cluster wins.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Sequence

import numpy as np

from fragalloc.actions import Action, ActionKind, ActionSpace
from fragalloc.catalog import FragmentCatalog, MutationResult
from fragalloc.config import FragAllocConfig
from fragalloc.harness.placement import (
    Divergence, PlacementError, Sql, StoreMap, TableLayout, is_connection_error,
    read_ranges, relocate, settle,
)
from fragalloc.topology import build_topology

APPLIED = "applied"
REJECTED = "rejected"
NO_OP = "no-op"

#: CockroachDB's reason when a range's lease and Raft leadership are apart.
NOT_LEADER = "local replica not raft leader"


@dataclass(frozen=True)
class StepOutcome:
    """Everything one executed action produced, for the environment and the log."""

    action: Action
    outcome: str                         # APPLIED, REJECTED or NO_OP
    statements: tuple[str, ...]          # what was sent, in order
    detail: str                          # "ok", the refusal, or the catalogue's reason
    bytes_moved: float                   # the catalogue's account; 0 unless applied
    catalog: FragmentCatalog             # the cluster's placement after the step
    divergences: tuple[Divergence, ...]  # read-back against what the outcome implies
    elapsed_s: float

    @property
    def diverged(self) -> bool:
        return bool(self.divergences)


class Executor:
    """Runs agent actions against the harness table."""

    def __init__(self, sql: Sql, stores: StoreMap, layout: TableLayout,
                 cfg: FragAllocConfig, *, settle_tries: int = 15,
                 settle_wait_s: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep,
                 lease_source: str = "builtin", wake_tries: int = 0) -> None:
        if len(stores.region_names) != cfg.n_regions:
            raise ValueError("store map and config disagree on the region count")
        self.sql, self.stores, self.layout, self.cfg = sql, stores, layout, cfg
        self.space = ActionSpace(cfg.catalog.max_fragments, cfg.n_regions)
        self.rtt = build_topology(cfg.topology, cfg.catalog.dataset_bytes).rtt
        self.settle_tries, self.settle_wait_s, self.sleep = settle_tries, settle_wait_s, sleep
        self.lease_source = lease_source
        #: Times a lease move refused for want of Raft leadership is retried
        #: after :meth:`_wake`. 0 records the refusal, as the paper's runs did.
        self.wake_tries = int(wake_tries)

    # ------------------------------------------------------------ planning

    def plan(self, intent: FragmentCatalog, index: int, range_ids: Sequence[int],
             ) -> tuple[FragmentCatalog, MutationResult, list[str]]:
        """What the action means, and the statements that bring it about.

        Pure: touches no database. ``range_ids[f]`` must be the range holding
        fragment ``f``.
        """
        expected = intent.copy()
        result = self.space.apply(expected, index, self.rtt)
        if not result.applied:
            return expected, result, []
        if len(range_ids) != intent.n_fragments:
            raise PlacementError(
                f"{len(range_ids)} ranges for {intent.n_fragments} fragments")

        action = self.space.decode(index)
        f = int(action.fragment)
        if action.kind is ActionKind.SPLIT:
            cut = int(expected.boundaries[f + 1])
            return expected, result, [
                f"ALTER TABLE {self.layout.table} SPLIT AT VALUES ({self.layout.cell_key(cut)})"]

        rid = int(range_ids[f])
        store = self.stores.store_of_region
        if action.kind is ActionKind.MOVE_LEASE:
            return expected, result, [
                f"ALTER RANGE {rid} RELOCATE LEASE TO {store[int(action.region)]}"]

        # MOVE_REPLICA_TO: exactly one region loses a replica, one gains it.
        lost = np.flatnonzero(intent.replicas[f] & ~expected.replicas[f])
        gained = np.flatnonzero(expected.replicas[f] & ~intent.replicas[f])
        if lost.size != 1 or gained.size != 1:
            raise AssertionError(f"replica move changed {lost.size} and {gained.size} regions")
        statements = [f"ALTER RANGE {rid} RELOCATE VOTERS FROM {store[int(lost[0])]} "
                      f"TO {store[int(gained[0])]}"]
        if expected.primary[f] != intent.primary[f]:
            # Only when the evicted replica was the primary (replication factor 1):
            # the lease must land where the catalogue says it does.
            statements.append(
                f"ALTER RANGE {rid} RELOCATE LEASE TO {store[int(expected.primary[f])]}")
        return expected, result, statements

    # ----------------------------------------------------------- executing

    def _run(self, stmt: str) -> tuple[bool, str]:
        if stmt.startswith("ALTER RANGE"):
            return relocate(self.sql, stmt)
        try:
            self.sql.query(stmt)
        except Exception as exc:  # noqa: BLE001 - classified here
            if is_connection_error(exc):
                raise
            text = str(exc).strip()
            return False, text.splitlines()[-1][:200] if text else repr(exc)
        return True, "ok"

    def _wake(self, cell: int) -> None:
        """A few spaced writes to one shard, changing nothing.

        CockroachDB moves a range's Raft leadership to its leaseholder only
        while the leader is ticking and sees the leaseholder caught up on the
        log. Under the workload the far leaseholder is behind; between windows
        the range may be asleep. Light writes give it a chance to do both.
        """
        for _ in range(6):
            self.sql.query(f"UPDATE {self.layout.table} SET v = v "
                           f"WHERE k = {self.layout.cell_key(cell)}")
            self.sleep(0.6)

    def step(self, intent: FragmentCatalog, index: int) -> StepOutcome:
        """Plan, execute, read back and compare. Raises if the cluster is gone."""
        t0 = time.monotonic()
        action = self.space.decode(index)
        ranges = read_ranges(self.sql, self.layout, self.lease_source)
        starts = [r.start_cell for r in ranges]
        if starts != intent.boundaries[:-1].tolist():
            raise PlacementError(
                f"cluster ranges start at cells {starts} but intent has fragments at "
                f"{intent.boundaries[:-1].tolist()}; resync the catalogue before acting")

        expected, result, statements = self.plan(intent, index, [r.range_id for r in ranges])
        sent: list[str] = []
        if not statements:
            outcome, detail, target = NO_OP, result.reason, intent
        else:
            outcome, detail = APPLIED, "ok"
            for stmt in statements:
                sent.append(stmt)
                ok, msg = self._run(stmt)
                for n in range(self.wake_tries):
                    if ok or NOT_LEADER not in msg:
                        break
                    self._wake(int(intent.boundaries[action.fragment]))
                    ok, msg = self._run(stmt)
                    if ok:
                        detail = f"ok after waking the range {n + 1} times"
                if not ok:
                    outcome, detail = REJECTED, msg
                    break
            target = expected if outcome == APPLIED else intent

        observed, divergences = settle(
            self.sql, self.stores, self.layout, self.cfg, target,
            tries=self.settle_tries if outcome == APPLIED else 3,
            wait_s=self.settle_wait_s, sleep=self.sleep, lease_source=self.lease_source)
        return StepOutcome(
            action=action, outcome=outcome, statements=tuple(sent), detail=detail,
            bytes_moved=float(result.bytes_moved) if outcome == APPLIED else 0.0,
            catalog=observed, divergences=tuple(divergences),
            elapsed_s=time.monotonic() - t0)

    # ------------------------------------------------------------ placing

    def place(self, target: FragmentCatalog) -> FragmentCatalog:
        """Move every range to ``target``'s placement; used at episode start.

        The table must already be split at ``target``'s boundaries and hold
        ``target``'s replica count (``create_table``, ``converge_replication``).
        Voters move first, pairwise, then the lease. A refusal or a read-back
        that still differs raises: an episode must not start from a placement
        other than the one the simulator's episodes start from.
        """
        store = self.stores.store_of_region
        last: PlacementError | None = None
        for _attempt in range(3):
            try:
                self._place_once(target, store)
                last = None
                break
            except PlacementError as exc:
                # The placement moved under us (a relocation still landing).
                # Read again and place from what is there now.
                last = exc
                self.sleep(self.settle_wait_s)
        if last is not None:
            raise last
        observed, divergences = settle(self.sql, self.stores, self.layout, self.cfg, target,
                                       tries=self.settle_tries, wait_s=self.settle_wait_s,
                                       sleep=self.sleep, lease_source=self.lease_source)
        if divergences:
            raise PlacementError("placement did not take: " + "; ".join(map(str, divergences)))
        return observed

    def _place_once(self, target: FragmentCatalog, store) -> None:
        ranges = read_ranges(self.sql, self.layout, self.lease_source)
        if [r.start_cell for r in ranges] != target.boundaries[:-1].tolist():
            raise PlacementError("table is not split at the target's boundaries")
        for f, r in enumerate(ranges):
            want = {store[i] for i in np.flatnonzero(target.replicas[f])}
            have = set(r.voter_stores)
            if len(want) != len(have):
                raise PlacementError(f"range {r.range_id} has {len(have)} voters, "
                                     f"target fragment {f} has {len(want)}")
            for a, b in zip(sorted(have - want), sorted(want - have)):
                ok, msg = relocate(self.sql, f"ALTER RANGE {r.range_id} RELOCATE VOTERS "
                                             f"FROM {a} TO {b}")
                if not ok:
                    raise PlacementError(f"placing fragment {f}: {msg}")
            lease = store[int(target.primary[f])]
            ok, msg = relocate(self.sql, f"ALTER RANGE {r.range_id} RELOCATE LEASE TO {lease}")
            if not ok and "already" not in msg:
                raise PlacementError(f"placing fragment {f}'s lease: {msg}")
