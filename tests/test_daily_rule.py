"""The rule that uses the previous day, and the workload options it is tested with."""
from dataclasses import replace

import numpy as np
import pytest

from fragalloc.config import FragAllocConfig
from fragalloc.policies import CostAwarePolicy
from fragalloc.simulator import ClusterSimulator

TRACE = "results/recorded/wikipedia-hours-test8.npz"


def sim(seed=0, **workload):
    cfg = FragAllocConfig()
    s = ClusterSimulator(cfg.evolve(workload=replace(cfg.workload, **workload)))
    s.reset(seed=seed)
    return s


def test_scores_the_next_hours_a_day_earlier_and_never_a_future_window():
    s = sim(trace=TRACE)
    rule = CostAwarePolicy(s.action_space, horizon=8, ahead=4)
    assert rule._demand(s) is s.last.window           # no history yet
    while s.window_index < 30:
        s.step(s.action_space.noop_index)
    asked, window = [], s.generator.window
    s.generator.window = lambda t: asked.append(t) or window(t)
    d = rule._demand(s)
    assert asked == [7, 8, 9, 10]                     # 31 to 34, less 24
    assert np.allclose(d.reads, np.mean([window(t).reads for t in asked], axis=0))
    with pytest.raises(ValueError):
        CostAwarePolicy(s.action_space, horizon=8, ahead=25)


def test_transaction_seed_changes_only_the_transactions():
    a, b, c = (sim(3, trace=TRACE, txn_seed=k).generator for k in (0, 1, 2))
    assert np.array_equal(a.window(5).reads, b.window(5).reads)
    assert not np.array_equal(a.template_cells, b.template_cells)
    assert not np.array_equal(b.template_cells, c.template_cells)


def test_shuffling_keeps_the_angles_and_every_other_draw():
    a, b = sim(4).generator, sim(4, shuffle_angles=True).generator
    assert np.array_equal(np.sort(a.cell_angles), np.sort(b.cell_angles))
    assert not np.array_equal(a.cell_angles, b.cell_angles)
    assert np.array_equal(a.template_cells, b.template_cells)
    assert np.array_equal(a.spike_multipliers, b.spike_multipliers)
