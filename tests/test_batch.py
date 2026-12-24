"""The batched pricing must agree with the reference cost model and simulator."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from fragalloc.actions import ActionKind
from fragalloc.agent.lookahead import _cost, fork
from fragalloc.batch import DemandCache, Placements, play
from fragalloc.config import FragAllocConfig
from fragalloc.policies import PricedFollowPolicy
from fragalloc.simulator import ClusterSimulator

BASE = FragAllocConfig()


def scrambled(steps=60, seed=11, volatility=2.0, **cost) -> ClusterSimulator:
    """A simulator after random valid actions, so shards are split and spread out."""
    cfg = BASE.evolve(workload=replace(BASE.workload, volatility=volatility),
                      cost=replace(BASE.cost, **cost))
    sim = ClusterSimulator(cfg)
    sim.reset(seed=seed)
    rng = np.random.default_rng(seed)
    for _ in range(steps):
        sim.step(int(rng.choice(np.flatnonzero(sim.action_space.applicable_mask(sim.catalog)))))
    return sim


def every_action(sim) -> np.ndarray:
    return np.flatnonzero(sim.action_space.applicable_mask(sim.catalog))


@pytest.mark.parametrize("steps", [0, 8, 60])
@pytest.mark.parametrize("cost", [
    {"read_consistency": "primary_only"}, {"read_consistency": "nearest_replica"},
    {"read_consistency": "primary_only", "commit": "gateway"},
    {"read_consistency": "primary_only", "write_ack": "all"},
    {"read_consistency": "primary_only", "write_ack": "primary", "two_phase_commit": False}])
def test_one_window_matches_the_simulator_for_every_action(steps, cost):
    sim = scrambled(steps, **cost)
    actions = every_action(sim)
    batch = Placements(sim.cfg, sim.topology, sim.generator, sim.catalog, len(actions))
    moved = batch.apply(sim.action_space, actions)
    ms, imbalance = batch.price(DemandCache(sim.generator)(sim.window_index + 1))
    for i, a in enumerate(actions):
        r = fork(sim).step(int(a))
        assert moved[i] == pytest.approx(r.bytes_moved)
        assert ms[i] == pytest.approx(r.cost.mean_latency_ms, rel=1e-9)
        assert imbalance[i] == pytest.approx(r.cost.load_imbalance, rel=1e-9)


@pytest.mark.parametrize("volatility,horizon", [(0.5, 16.0), (4.0, 1.0)])
def test_playing_forward_matches_the_simulator_and_the_rule(volatility, horizon):
    sim = scrambled(20, volatility=volatility, read_consistency="primary_only")
    actions, depth = every_action(sim), 12
    cache, t = DemandCache(sim.generator), sim.window_index
    batch = Placements(sim.cfg, sim.topology, sim.generator, sim.catalog, len(actions))
    totals = play(batch, sim.action_space, actions,
                  [cache(t + h) for h in range(1, depth + 1)], horizon)[-1]
    rule = PricedFollowPolicy(sim.action_space, horizon=horizon)
    for i in range(0, len(actions), 7):
        trial, a, total = fork(sim), int(actions[i]), 0.0
        for _ in range(depth):
            r = trial.step(a)
            total += _cost(sim.cfg, r.cost.mean_latency_ms, r.bytes_moved, r.cost.load_imbalance)
            rule.reset()
            a = rule.act(trial)
        assert totals[i] == pytest.approx(total, rel=1e-9)


def test_pricing_leaves_the_catalogue_alone():
    sim = scrambled(20)
    before = sim.catalog.boundaries.copy(), sim.catalog.primary.copy(), sim.catalog.replicas.copy()
    actions = every_action(sim)
    assert any(sim.action_space.decode(int(a)).kind == ActionKind.SPLIT for a in actions)
    Placements(sim.cfg, sim.topology, sim.generator, sim.catalog, len(actions)).apply(
        sim.action_space, actions)
    for x, y in zip(before, (sim.catalog.boundaries, sim.catalog.primary, sim.catalog.replicas)):
        np.testing.assert_array_equal(x, y)
