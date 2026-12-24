"""The look-ahead agent: features, labels, weights, and the cluster adapter."""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from fragalloc.actions import ActionKind
from fragalloc.agent.lookahead import (
    ActionFeatures, LookaheadPolicy, fork, lookahead_savings)
from fragalloc.config import FragAllocConfig
from fragalloc.simulator import ClusterSimulator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
WEIGHTS = ROOT / "results" / "recorded" / "lookahead-v4.npz"
BASE = FragAllocConfig()
CFG = BASE.evolve(workload=replace(BASE.workload, volatility=4.0),
                  cost=replace(BASE.cost, read_consistency="primary_only"),
                  episode=replace(BASE.episode, windows_per_episode=30))


def started(seed=1000, steps=5) -> ClusterSimulator:
    sim = ClusterSimulator(CFG)
    sim.reset(seed=seed)
    for _ in range(steps):
        sim.step(sim.action_space.noop_index)
    return sim


def test_one_finite_row_per_applicable_action_and_state_is_untouched():
    sim = started()
    before = sim.catalog.primary.copy(), sim.catalog.replicas.copy(), sim.window_index
    actions, savings, rows = ActionFeatures(CFG, sim.topology)(sim)
    assert list(actions) == list(np.flatnonzero(sim.action_space.applicable_mask(sim.catalog)))
    assert rows.shape == (len(actions), 110) and np.isfinite(rows).all()
    assert savings[-1] == 0 and actions[-1] == sim.action_space.noop_index
    np.testing.assert_array_equal(before[0], sim.catalog.primary)
    np.testing.assert_array_equal(before[1], sim.catalog.replicas)
    assert before[2] == sim.window_index


def test_acting_never_reads_a_future_window():
    sim = started()
    seen, real = [], sim.generator.window
    sim.generator.window = lambda t: (seen.append(t), real(t))[1]
    LookaheadPolicy.load(WEIGHTS).act(sim)
    assert seen and max(seen) <= sim.window_index


def test_labels_are_the_cost_saved_against_doing_nothing():
    sim = started()
    noop = sim.action_space.noop_index
    actions = np.flatnonzero(sim.action_space.applicable_mask(sim.catalog))
    labels = lookahead_savings(sim, actions, windows=1)
    assert labels[-1] == 0

    def one_window(a):
        t = fork(sim)
        r = t.step(int(a))
        return (r.cost.mean_latency_ms / 100 + 0.30 * r.bytes_moved / 10e9   # 2000 GB over 200 windows
                + 0.10 * r.cost.load_imbalance)
    for i in (0, len(actions) // 2):
        assert labels[i] == pytest.approx(one_window(noop) - one_window(actions[i]), abs=1e-5)
    assert sim.last.step_index == 5


def test_a_large_margin_stops_data_movement_and_splits():
    space = started().action_space
    policy = LookaheadPolicy.load(WEIGHTS, margin=100.0)
    sim = started()
    for _ in range(15):
        a = policy.act(sim)
        assert space.decode(a).kind in (ActionKind.MOVE_LEASE, ActionKind.NOOP)
        assert sim.step(a).bytes_moved == 0


def test_splits_can_be_switched_off():
    sim = started()
    space, policy = sim.action_space, LookaheadPolicy([], margin=0.0)
    actions = np.array([space.encode(ActionKind.SPLIT, 0), space.noop_index])
    savings, rows = np.array([1.0, 0.0], np.float32), np.zeros((2, 110), np.float32)
    policy.networks = [{"mean": 0.0, "std": 1.0, **{f"w{i}": np.zeros((a, b), np.float32)
                        for i, (a, b) in enumerate(((4, 110), (4, 4), (1, 4)))},
                        **{f"b{i}": np.zeros(n, np.float32) for i, n in enumerate((4, 4, 1))}}]
    assert policy.choose(space, actions, savings, rows) == actions[0]
    policy.allow_split = False
    assert policy.choose(space, actions, savings, rows) == space.noop_index


def test_weights_survive_a_round_trip(tmp_path):
    a = LookaheadPolicy.load(WEIGHTS)
    a.save(tmp_path / "copy.npz")
    b = LookaheadPolicy.load(tmp_path / "copy.npz")
    assert a.margin == b.margin == 0.5
    sim = started()
    x = ActionFeatures(CFG, sim.topology)(sim)
    np.testing.assert_array_equal(a.scores(*x[1:]), b.scores(*x[1:]))


@pytest.mark.parametrize("name", ["aware", "lookahead"])
def test_the_cluster_adapter_gives_the_simulators_choice(name):
    """Same placement and same windows in, same action out."""
    import cluster_episode
    from fragalloc.policies import CostAwarePolicy
    from test_harness_env import make_env

    env, _ = make_env()
    env.reset(seed=2000)
    choose = cluster_episode.chooser(name, env, None, 2000)
    view = cluster_episode.simulator_view(env)
    sim = ClusterSimulator(env.cfg)
    sim.reset(seed=2000)
    np.testing.assert_array_equal(sim.catalog.primary, env.catalog.primary)
    direct = (CostAwarePolicy(env.space, horizon=0.25) if name == "aware"
              else LookaheadPolicy.load(WEIGHTS))
    if name == "aware":       # reads placement and demand only, so it must agree exactly
        assert choose(None) == direct.act(sim)
    else:                     # also reads measured load, which the fake cluster samples
        assert choose(None) == direct.act(view)
    for _ in range(3):
        _, _, _, _, info = env.step(choose(None))
        assert info["outcome"] in ("applied", "no_op")


def test_the_published_agents_load_by_name_on_the_cluster():
    pytest.importorskip("stable_baselines3")
    import cluster_episode
    from test_harness_env import make_env

    env, _ = make_env()
    obs, _ = env.reset(seed=2000)
    for name in (*cluster_episode.PUBLISHED_AGENTS, "adaptive", "adaptive-nosplit", "aware32",
                 "both", "combined", "combined-nosplit"):
        action = cluster_episode.chooser(name, env, None, 2000)(obs)
        assert env.action_masks()[action]


def test_a_network_without_forecast_inputs_scores_the_same_in_a_combined_agent():
    from combine_agents import widen

    policy = LookaheadPolicy.load(WEIGHTS.parent / "lookahead-both.npz")
    rows = np.random.default_rng(0).normal(size=(7, 121)).astype(np.float32)
    wide = np.concatenate([rows[:, :110], np.full((7, 3), 5.0, np.float32), rows[:, 110:]], 1)
    before = policy.scores(np.zeros(7, np.float32), rows)
    policy.networks = [widen(n) for n in policy.networks]
    np.testing.assert_allclose(policy.scores(np.zeros(7, np.float32), wide), before, rtol=1e-5)
