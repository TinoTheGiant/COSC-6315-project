"""An agent that starts as the priced-follow rule and learns corrections to it.

The plain agent must discover from reward alone what a rule can compute in one
line: which shard would gain most from which region, net of the charge for
getting it there. The rule beats it (docs/results-log.md, 22 December 2026).
Here that estimate is given to the agent as a prior on its action values::

    Q(s, a) = scale * net(s, a) + f(s, a)

``net`` is :func:`fragalloc.policies.priced_net`, zero for NOOP and just below it for
SPLIT, and
``f`` is the network, whose last layer starts at zero. Before any training the
greedy policy is therefore the rule; whatever the agent scores beyond the rule
is what learning added.

``net`` is appended to the observation, so the replay buffer stores it and the
target network sees it for next states with no extra machinery.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import torch as th
from gymnasium import spaces
from stable_baselines3.dqn.policies import DQNPolicy, QNetwork

from fragalloc.env import observe
from fragalloc.observation import ObservationEncoder
from fragalloc.policies import priced_net
from fragalloc.simulator import ClusterSimulator

#: Just below NOOP, so an untrained agent stays put rather than splitting.
SPLIT_PRIOR = -1e-3


def action_prior(sim: ClusterSimulator, horizon: float) -> np.ndarray:
    """``(n_actions,)`` estimated net saving of each action, in reward units."""
    space, catalog = sim.action_space, sim.catalog
    net = priced_net(sim, horizon)
    prior = np.zeros(space.n, dtype=np.float32)
    n, block = catalog.n_fragments, space.max_fragments * space.n_regions
    # A lease move applies where a replica is held, a replica move where not.
    # priced_net already charges the second kind and not the first.
    prior[:n * space.n_regions] = np.where(catalog.replicas, net, 0.0).ravel()
    prior[block:block + n * space.n_regions] = np.where(catalog.replicas, 0.0, net).ravel()
    # The rule never splits. Exactly zero would tie with NOOP and win the argmax.
    prior[2 * block:space.noop_index] = SPLIT_PRIOR
    return prior


def guided_observation(encoder: ObservationEncoder, sim: ClusterSimulator,
                       horizon: float) -> np.ndarray:
    return np.concatenate([observe(encoder, sim), action_prior(sim, horizon)])


def guided_space(base: spaces.Box, n_actions: int) -> spaces.Box:
    pad = np.full(n_actions, np.inf, dtype=np.float32)
    return spaces.Box(np.concatenate([base.low, -pad]), np.concatenate([base.high, pad]),
                      dtype=np.float32)


def policy_observation(model: Any, encoder: ObservationEncoder,
                       sim: ClusterSimulator) -> np.ndarray:
    """The observation ``model`` was trained on: plain, or with the prior appended."""
    horizon = getattr(model, "prior_horizon", None)
    return observe(encoder, sim) if horizon is None else guided_observation(encoder, sim, horizon)


class GuidedQNetwork(QNetwork):
    def __init__(self, *args: Any, prior_scale: float = 1.0, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.prior_scale = float(prior_scale)
        self.n_actions = int(self.action_space.n)

    def forward(self, obs: th.Tensor) -> th.Tensor:
        return super().forward(obs) + self.prior_scale * obs[:, -self.n_actions:]


class GuidedDQNPolicy(DQNPolicy):
    def __init__(self, *args: Any, prior_scale: float = 1.0, **kwargs: Any) -> None:
        self.prior_scale = float(prior_scale)
        super().__init__(*args, **kwargs)

    def make_q_net(self) -> GuidedQNetwork:
        args = self._update_features_extractor(self.net_args, features_extractor=None)
        net = GuidedQNetwork(**args, prior_scale=self.prior_scale)
        return net.to(self.device)

    def _build(self, lr_schedule: Any) -> None:
        super()._build(lr_schedule)
        # After SB3's own initialization, so nothing overwrites it.
        with th.no_grad():
            for net in (self.q_net, self.q_net_target):
                net.q_net[-1].weight.zero_()
                net.q_net[-1].bias.zero_()

    def _get_constructor_parameters(self) -> dict[str, Any]:
        return {**super()._get_constructor_parameters(), "prior_scale": self.prior_scale}
