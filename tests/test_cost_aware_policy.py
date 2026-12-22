"""The cost-aware rule: the control for whether the agent's trade needs learning."""

from dataclasses import replace

import numpy as np
import pytest

from fragalloc.actions import ActionKind, ActionSpace
from fragalloc.config import FragAllocConfig
from fragalloc.policies import CostAwarePolicy, PricedFollowPolicy, rollout
from fragalloc.simulator import ClusterSimulator


def _cfg(w=0.30):
    cfg = FragAllocConfig()
    return cfg.evolve(workload=replace(cfg.workload, volatility=4.0),
                      cost=replace(cfg.cost, read_consistency="primary_only"),
                      reward=replace(cfg.reward, w_migration=w),
                      episode=replace(cfg.episode, windows_per_episode=40))


def _run(cfg, **kwargs):
    sim = ClusterSimulator(cfg)
    policy = CostAwarePolicy(sim.action_space, **kwargs)
    return sim, policy, rollout(sim, policy, seed=1000)


def test_every_action_it_issues_is_applicable():
    cfg = _cfg()
    sim = ClusterSimulator(cfg)
    policy = CostAwarePolicy(sim.action_space, horizon=5, allow_split=True)
    sim.reset(seed=1000)
    kinds = set()
    while not sim.last.done:
        action = policy.act(sim)
        assert sim.action_space.applicable_mask(sim.catalog)[action]
        kinds.add(sim.action_space.decode(action).kind)
        sim.step(action)
    assert ActionKind.SPLIT in kinds and ActionKind.MOVE_REPLICA_TO in kinds


def test_a_prohibitive_price_stops_all_data_movement():
    _, _, records = _run(_cfg(w=1e9), horizon=5)
    assert sum(r["bytes_moved"] for r in records) == 0.0


def test_a_higher_price_moves_less():
    moved = [sum(r["bytes_moved"] for r in _run(_cfg(w), horizon=3)[2]) for w in (0.05, 2.0)]
    assert moved[1] < moved[0]


def test_without_split_the_shards_never_change():
    sim, _, _ = _run(_cfg(), horizon=5)
    assert sim.catalog.n_fragments == sim.cfg.catalog.initial_fragments


def test_choosing_does_not_disturb_the_simulator():
    sim = ClusterSimulator(_cfg())
    sim.reset(seed=1000)
    before = sim.catalog.replicas.copy(), sim.catalog.primary.copy()
    CostAwarePolicy(sim.action_space, horizon=5, allow_split=True).act(sim)
    assert np.array_equal(before[0], sim.catalog.replicas)
    assert np.array_equal(before[1], sim.catalog.primary)


def test_horizon_must_be_positive():
    with pytest.raises(ValueError):
        CostAwarePolicy(ActionSpace(20, 6), horizon=0)


def _priced(w, horizon=5):
    sim = ClusterSimulator(_cfg(w))
    return sum(r["bytes_moved"] for r in
               rollout(sim, PricedFollowPolicy(sim.action_space, horizon=horizon), seed=1000))


def test_priced_follow_moves_less_as_the_price_rises_and_nothing_when_prohibitive():
    assert _priced(0.05) > _priced(0.30) > 0.0 == _priced(1e9)


def test_priced_follow_only_issues_applicable_actions():
    sim = ClusterSimulator(_cfg())
    policy = PricedFollowPolicy(sim.action_space, horizon=8)
    sim.reset(seed=1000)
    while not sim.last.done:
        action = policy.act(sim)
        assert sim.action_space.applicable_mask(sim.catalog)[action]
        sim.step(action)
