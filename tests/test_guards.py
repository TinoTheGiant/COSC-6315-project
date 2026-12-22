"""Closed actions, slow copies and the gateway commit: the stress-test switches."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from fragalloc.actions import ActionKind, GuardedActionSpace
from fragalloc.catalog import FragmentCatalog
from fragalloc.config import FragAllocConfig
from fragalloc.policies import CostAwarePolicy
from fragalloc.simulator import ClusterSimulator, SlowCopySimulator
from test_harness_env import make_env

CFG = FragAllocConfig()
CFG = CFG.evolve(cost=replace(CFG.cost, read_consistency="primary_only"),
                 episode=replace(CFG.episode, windows_per_episode=30))


def catalog():
    return FragmentCatalog(CFG.catalog, CFG.workload.n_cells, CFG.n_regions)


def lease_for(space, cat, f):
    r = next(int(r) for r in np.flatnonzero(cat.replicas[f]) if r != cat.primary[f])
    return space.encode(ActionKind.MOVE_LEASE, f, r)


def test_a_closed_action_reopens_and_follows_its_shard_through_a_split():
    space, cat = GuardedActionSpace(CFG.catalog.max_fragments, CFG.n_regions), catalog()
    a = lease_for(space, cat, 3)
    space.close(cat, a, 2)
    assert not space.applicable_mask(cat)[a]
    cat.split(0)                                       # shard 3 is now shard 4
    moved = space.encode(ActionKind.MOVE_LEASE, 4, space.decode(a).region)
    assert not space.applicable_mask(cat)[moved]
    space.tick()
    assert not space.applicable_mask(cat)[moved]
    space.tick()
    assert space.applicable_mask(cat)[moved]


def test_the_cluster_does_not_retry_a_refused_lease_move_until_the_wait_is_over():
    env, cluster = make_env()
    env.refusal_wait = 2
    env.reset(seed=2000)
    a = lease_for(env.space, env.catalog, 0)
    cluster.refuse_next = "refusing to transfer lease"
    _, _, _, _, info = env.step(a)
    assert info["outcome"] == "rejected" and not info["action_mask"][a]
    shard = [env.space.encode(ActionKind.MOVE_LEASE, 0, r) for r in range(CFG.n_regions)]
    assert not info["action_mask"][shard].any()        # the range is stuck, not the target
    _, _, _, _, info = env.step(a)                     # a policy that ignores the mask
    assert info["outcome"] == "no-op" and not info["statements"]


def test_without_a_wait_the_cluster_behaves_as_before():
    env, cluster = make_env()
    env.reset(seed=2000)
    a = lease_for(env.space, env.catalog, 0)
    cluster.refuse_next = "refusing to transfer lease"
    assert env.step(a)[4]["action_mask"][a]


@pytest.mark.parametrize("wait", [0, 1, 3])
def test_a_slow_copy_lands_late_and_is_charged_once(wait):
    sim = SlowCopySimulator(CFG, copy_windows=wait)
    sim.reset(seed=5)
    region = int(np.flatnonzero(~sim.catalog.replicas[0])[0])
    a = sim.action_space.encode(ActionKind.MOVE_REPLICA_TO, 0, region)
    base = ClusterSimulator(CFG)
    base.reset(seed=5)
    first = sim.step(a)
    assert first.bytes_moved == base.step(a).bytes_moved > 0
    for _ in range(wait - 1):
        assert not sim.catalog.replicas[0, region]
        assert sim.step(a).bytes_moved == 0            # already on its way
    assert sim.catalog.replicas[0, region]


def test_no_delay_is_the_base_simulator():
    a, b = ClusterSimulator(CFG), SlowCopySimulator(CFG, copy_windows=0)
    a.reset(seed=3), b.reset(seed=3)
    pa, pb = (CostAwarePolicy(s.action_space, horizon=4.0) for s in (a, b))
    while not a.last.done:
        x, y = a.step(pa.act(a)), b.step(pb.act(b))
        assert x.cost.mean_latency_ms == y.cost.mean_latency_ms
        assert x.bytes_moved == y.bytes_moved


def test_a_gateway_commit_costs_one_round_from_the_origin():
    from fragalloc.cost import evaluate
    sim = ClusterSimulator(CFG)
    w = sim.last.window
    cost = {c: evaluate(sim.catalog, w, sim.generator, sim.topology,
                        replace(CFG.cost, commit=c)).mean_txn_latency_ms
            for c in ("best_participant", "gateway")}
    none = evaluate(sim.catalog, w, sim.generator, sim.topology,
                    replace(CFG.cost, two_phase_commit=False)).mean_txn_latency_ms
    assert none < cost["gateway"] < cost["best_participant"]


def test_a_lease_move_refused_for_raft_leadership_is_retried_after_waking_the_range():
    env, cluster = make_env()
    env.executor.wake_tries, env.executor.sleep = 1, lambda s: None
    env.reset(seed=2000)
    a = lease_for(env.space, env.catalog, 0)
    cluster.refuse_next = "refusing to transfer lease: local replica not raft leader"
    _, _, _, _, info = env.step(a)
    assert info["outcome"] == "applied"
    assert env.catalog.primary[0] == env.space.decode(a).region
    assert any(s.startswith("UPDATE") for s in cluster.statements)
