"""The guided agent: before it learns, it must be exactly the priced-follow rule."""

from dataclasses import replace

import numpy as np
import pytest

pytest.importorskip("stable_baselines3")

from fragalloc.agent.config import DQNConfig
from fragalloc.agent.guided import GuidedDQNPolicy, action_prior
from fragalloc.agent.masked_dqn import MaskedDQN
from fragalloc.agent.policy import LearnedPolicy
from fragalloc.agent.train import SeedRotatingEnv, train
from fragalloc.config import FragAllocConfig
from fragalloc.policies import PricedFollowPolicy
from fragalloc.simulator import ClusterSimulator

BASE = FragAllocConfig()
CFG = BASE.evolve(workload=replace(BASE.workload, volatility=4.0),
                  cost=replace(BASE.cost, read_consistency="primary_only"),
                  episode=replace(BASE.episode, windows_per_episode=60))


def _untrained(tmp_path):
    env = SeedRotatingEnv(CFG, [0], prior_horizon=1.0)
    model = MaskedDQN(GuidedDQNPolicy, env, policy_kwargs={"prior_scale": 3.0},
                      buffer_size=100, device="cpu")
    model.prior_horizon = 1.0
    model.save(tmp_path / "m")
    return LearnedPolicy(tmp_path / "m.zip", CFG)


def test_untrained_guided_agent_is_the_rule(tmp_path):
    agent = _untrained(tmp_path)
    sim = ClusterSimulator(CFG)
    sim.reset(seed=1000)
    rule, acted = PricedFollowPolicy(sim.action_space, horizon=1.0), 0
    while not sim.last.done:
        rule.reset()                       # the agent has no queue; compare choices afresh
        a, b = agent.act(sim), rule.act(sim)
        assert a == b
        acted += a != sim.action_space.noop_index
        sim.step(a)
    assert acted > 10


def test_prior_favours_only_applicable_moves():
    sim = ClusterSimulator(CFG)
    prior = action_prior(sim, 1.0)
    assert np.count_nonzero(prior) > 0
    base, noop = sim.action_space._split_base, sim.action_space.noop_index
    assert prior[noop] == 0.0 and (prior[base:noop] < 0.0).all()
    assert not prior[:base][~sim.action_space.applicable_mask(sim.catalog)[:base]].any()


def test_training_changes_it_and_the_archive_round_trips(tmp_path):
    cfg = DQNConfig(total_timesteps=600, learning_starts=100, eval_every_steps=300,
                    eval_episodes=1, buffer_size=1000, prior_horizon=1.0, gamma=0.9,
                    reward_offset=1.4, select_on="cost", learning_rate=1e-2)
    out = train(cfg, CFG, tmp_path, tensorboard=False)
    policy = LearnedPolicy(out / "final_model.zip", CFG)
    assert policy.model.q_net.prior_scale == 3.0
    assert policy.model.q_net.q_net[-1].weight.abs().sum() > 0


def test_reward_offset_only_shifts_the_reward():
    a, b = SeedRotatingEnv(CFG, [0]), SeedRotatingEnv(CFG, [0], reward_offset=1.4)
    a.reset(), b.reset()
    noop = a.sim.action_space.noop_index
    assert b.step(noop)[1] == pytest.approx(a.step(noop)[1] + 1.4)
