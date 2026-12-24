"""The forecast, the planning features, and the score and hill-climb scripts."""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("pandas")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import hill_climb  # noqa: E402
import score_agent  # noqa: E402
from fragalloc.agent.lookahead import LAGS, PLAN, ActionFeatures, _shift  # noqa: E402
from fragalloc.forecast import forecast  # noqa: E402
from fragalloc.simulator import ClusterSimulator  # noqa: E402

REFERENCE = {"weights": str(score_agent.REFERENCE)}


def started(volatility=1.0, seed=20_100, steps=20) -> ClusterSimulator:
    sim = ClusterSimulator(score_agent.config(volatility))
    sim.reset(seed=seed)
    for _ in range(steps):
        sim.step(sim.action_space.noop_index)
    return sim


@pytest.mark.parametrize("volatility", [0.5, 1.0, 2.0])
def test_the_forecast_beats_assuming_demand_stays_put(volatility):
    sim = started(volatility)
    window, wins = sim.generator.window, 0
    for t in range(10, 190, 10):
        ahead = forecast(window(t), window(t - 2), 4)[-1]
        wins += _shift(ahead, window(t + 4)) < _shift(window(t), window(t + 4))
    assert wins >= 13


def test_the_forecast_keeps_totals_and_holds_a_surge():
    window = started().last.window
    calm = replace(window, index=window.index - 2)
    surge = np.ones(window.reads.shape[1])
    surge[2] = 5.0
    now = replace(window, reads=window.reads * surge, writes=window.writes * surge,
                  txn_counts=window.txn_counts * surge)
    ahead = forecast(now, calm, 6)
    assert [w.index for w in ahead] == list(range(window.index + 1, window.index + 7))
    for w in ahead:
        assert w.total_requests == pytest.approx(now.total_requests)
        assert _shift(w, now) < 0.01            # a surge is held, not continued


def test_planning_features_read_no_future_window():
    sim = started()
    seen, real = [], sim.generator.window
    sim.generator.window = lambda t: (seen.append(t), real(t))[1]
    actions, savings, rows = ActionFeatures(sim.cfg, sim.topology, LAGS, PLAN)(sim)
    assert max(seen) <= sim.window_index
    assert rows.shape == (len(actions), 124) and np.isfinite(rows).all()
    plain = ActionFeatures(sim.cfg, sim.topology, LAGS)(sim)[2]
    tail = len(LAGS) + 1 + 1 + len(LAGS) - 1
    np.testing.assert_array_equal(rows[:, :-tail - len(PLAN)], plain[:, :-tail])
    np.testing.assert_array_equal(rows[:, -tail:], plain[:, -tail:])


def test_the_reference_scores_100_and_a_cost_rise_is_refused():
    p = {"latency": 120.0, "accuracy": 20.0, "fragmentation": 4.0, "speed": 8.0, "cost": 1.3}
    assert score_agent.score(p, p) == pytest.approx(100)
    faster = {**p, "latency": 110.0}
    assert score_agent.score(faster, p) > 100 and not hill_climb.refusal(faster, p, p, 0.1)
    assert hill_climb.refusal({**faster, "cost": 1.31}, p, p, 0.1) == "cost rose"
    assert "accuracy" in hill_climb.refusal({**p, "latency": 90.0, "accuracy": 18.0}, p, p, 0.1)


def test_every_step_changes_one_setting_and_the_splits_do_not_overlap():
    best = {**REFERENCE, "networks": 6, "margin": 0.0, "margin_per_shift": 0.7,
            "split_share": 1.0, "lease_margin": 0.0}
    found = hill_climb.steps(best, [REFERENCE["weights"]], {REFERENCE["weights"]: 6})
    assert found and all(sum(s[k] != best[k] for k in best) == 1 for s in found)
    seeds = [set(s) for s in score_agent.SPLITS.values()]
    assert not set.intersection(*seeds) and sum(map(len, seeds)) == len(set.union(*seeds))


def test_settings_survive_saving(tmp_path):
    policy = score_agent.build({**REFERENCE, "networks": 2, "split_share": 0.5,
                                "lease_margin": 0.02, "margin": 0.1})
    policy.save(tmp_path / "x.npz")
    again = score_agent.build({"weights": str(tmp_path / "x.npz")})
    assert (len(again.networks), again.split_share, again.lease_margin, again.margin,
            again.margin_per_shift) == (2, 0.5, 0.02, 0.1, 0.7)
