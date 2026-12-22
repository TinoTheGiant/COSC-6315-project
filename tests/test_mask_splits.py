"""The splitting ablation: an agent trained without SPLIT never splits, anywhere."""

from dataclasses import replace

import numpy as np
import pytest

pytest.importorskip("stable_baselines3")

from fragalloc.actions import ActionKind
from fragalloc.agent.config import DQNConfig
from fragalloc.agent.policy import LearnedPolicy
from fragalloc.agent.train import SeedRotatingEnv, train
from fragalloc.config import FragAllocConfig
from fragalloc.simulator import ClusterSimulator

CFG = FragAllocConfig().evolve(episode=replace(FragAllocConfig().episode, windows_per_episode=20))


def _kinds(env, mask):
    return {env.sim.action_space.decode(i).kind for i in np.flatnonzero(mask)}


def test_only_splits_are_removed_from_the_mask():
    with_, without = (SeedRotatingEnv(CFG, [0], mask_splits=m) for m in (False, True))
    with_.reset(), without.reset()
    a, b = with_.action_masks(), without.action_masks()
    assert _kinds(with_, a) - _kinds(without, b) == {ActionKind.SPLIT}
    kept = [i for i in range(a.size)
            if with_.sim.action_space.decode(i).kind is not ActionKind.SPLIT]
    assert np.array_equal(a[kept], b[kept])


@pytest.mark.parametrize("mask_splits", [True, False])
def test_the_archive_remembers_and_evaluation_obeys(tmp_path, mask_splits):
    agent = DQNConfig(total_timesteps=400, learning_starts=100, eval_every_steps=200,
                      eval_episodes=1, buffer_size=1000, mask_splits=mask_splits)
    out = train(agent, CFG, tmp_path, tensorboard=False)
    policy = LearnedPolicy(out / "final_model.zip", CFG)
    assert policy.metadata["mask_splits"] is mask_splits
    # Make SPLIT the favourite action, so only the mask can stop it.
    import torch
    sim = ClusterSimulator(CFG)
    sim.reset(seed=1000)
    with torch.no_grad():
        policy.model.q_net.q_net[-1].bias[sim.action_space._split_base] = 1e6
    kind = sim.action_space.decode(policy.act(sim)).kind
    assert (kind is ActionKind.SPLIT) is (not mask_splits)
