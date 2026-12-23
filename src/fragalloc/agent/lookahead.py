"""An agent that learns from look-ahead in the simulator instead of from DQN.

Why it exists. A DQN started from the priced-follow rule got worse as it
trained: the differences between good actions are a few hundredths of a cost
unit per window, smaller than the error in its value estimates. In the
simulator those differences can be measured instead of bootstrapped. For a
state, try every applicable action, follow a fixed rule for the remaining
windows of a short look-ahead, and record how much cost each action saved
against doing nothing (:func:`lookahead_savings`). A network is then fitted to
those savings. Repeated with the fitted policy visiting the states, this is the
AggreVaTe scheme (Ross and Bagnell, 2014): the rule that plays the look-ahead
stays fixed, so it is not policy iteration.

One small network scores every action. It sees features of that action
(:class:`ActionFeatures`), so what it learns about one shard and region applies
to all of them. The flat 703-input network has to learn each separately.

What is used where: the look-ahead reads future windows, so it is available in
training only. The policy sees the window just finished and the one before it,
like the hand-written rules, and scores actions with the cost model on that
demand, as :class:`~fragalloc.policies.CostAwarePolicy` does.

Weights are plain numpy arrays in an ``.npz``, so acting needs no torch.
"""

from __future__ import annotations

import copy
from pathlib import Path

import numpy as np

from fragalloc.actions import ActionKind
from fragalloc.config import FragAllocConfig
from fragalloc.cost import evaluate
from fragalloc.env import observe
from fragalloc.observation import ObservationEncoder
from fragalloc.policies import PricedFollowPolicy, priced_net
from fragalloc.reward import reward
from fragalloc.simulator import ClusterSimulator

#: The network learns a correction to this multiple of the one-window saving.
PRIOR_SCALE = 3.0
#: Added to a tie so that doing nothing wins it.
TIE = 1e-6
#: Windows back at which the adaptive agent also prices each move. How the
#: price of a move changed over these is how it can tell slow drift from fast.
LAGS = (0, 2, 4, 8, 16)


def _cost(cfg: FragAllocConfig, latency_ms: float, bytes_moved: float, imbalance: float) -> float:
    """The objective for one window: the reward's negative, without penalties."""
    return -reward(cfg, mean_latency_ms=latency_ms, bytes_moved=bytes_moved,
                   load_imbalance=imbalance, applied=True, is_noop=False)


def _placement_cost(sim, catalog, window, bytes_moved: float) -> float:
    c = evaluate(catalog, window, sim.generator, sim.topology, sim.cfg.cost)
    return _cost(sim.cfg, c.mean_latency_ms, bytes_moved, c.load_imbalance)


def demand_gain(sim, catalog, window) -> np.ndarray:
    """``(F, R)`` latency cost one window would save with each shard's primary in
    each region, before any movement charge."""
    demand = catalog.aggregate_cells(window.reads + window.writes)
    ms = demand @ sim.topology.rtt / window.total_requests
    here = ms[np.arange(catalog.n_fragments), catalog.primary][:, None]
    w = sim.cfg.reward
    return w.w_latency * (here - ms) / w.latency_scale_ms


def _shift(a, b) -> float:
    """Share of demand that changed cell or region between two windows (0 to 1)."""
    x, y = a.reads + a.writes, b.reads + b.writes
    return float(np.abs(x / x.sum() - y / y.sum()).sum() / 2)


class ActionFeatures:
    """One row of features per applicable action, no-op last.

    With ``lags`` the row also holds what the move would have saved per window
    at each lag, its movement charge, the migration weight, and how far demand
    has shifted. Volatility itself is never given: a deployed policy cannot
    read it.
    """

    def __init__(self, cfg: FragAllocConfig, topology, lags: tuple[int, ...] = ()) -> None:
        self.lags = tuple(int(k) for k in lags)
        self.encoder = ObservationEncoder(cfg, topology)
        self.shape = (cfg.catalog.max_fragments, cfg.n_regions)

    def __call__(self, sim) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """``(action indices, one-window saving, features)``."""
        space, catalog, window, n_reg = sim.action_space, sim.catalog, sim.last.window, self.shape[1]
        previous = sim.generator.window(max(0, sim.window_index - 1))
        obs, layout = observe(self.encoder, sim), self.encoder.layout
        per_region = [obs[layout[k]].reshape(self.shape) for k in
                      ("read_demand", "write_demand", "txn_demand", "replicas", "primary")]
        size = obs[layout["fragment_size"]]
        cluster = np.concatenate([obs[layout["region_ops"]], obs[layout["region_storage"]],
                                  obs[layout["churn"]][:3], obs[layout["scalars"]]])
        n_shard = 5 * n_reg + 1

        def shard(f: int) -> np.ndarray:
            if not 0 <= f < catalog.n_fragments:
                return np.zeros(n_shard)
            return np.concatenate([*(p[f] for p in per_region), [size[f] * 6]])

        # A shard, and what its two neighbours in key order look like.
        near = slice(2 * n_reg, n_shard)
        shards = [np.concatenate([shard(f), shard(f - 1)[near], shard(f + 1)[near]])
                  for f in range(catalog.n_fragments)]
        n_context = n_shard + 2 * (n_shard - 2 * n_reg)

        net = priced_net(sim, 1.0)
        base = [_placement_cost(sim, catalog, w, 0.0) for w in (window, previous)]
        past = [sim.generator.window(max(0, sim.window_index - k)) for k in self.lags]
        gains = [demand_gain(sim, catalog, w) for w in past]
        weights = sim.cfg.reward
        shift = [_shift(window, w) for w in past[1:]]
        rtt = sim.topology.rtt / sim.topology.rtt.max()
        actions = np.flatnonzero(space.applicable_mask(catalog))
        savings, rows = [], []
        for index in actions:
            action = space.decode(int(index))
            kind = np.zeros(4)
            kind[action.kind] = 1
            to, distance = np.zeros(n_reg), np.zeros(n_reg)
            saving, priced, context = [0.0, 0.0], 0.0, np.zeros(n_context)
            lagged, moved = [0.0] * len(past), 0.0
            if action.kind is not ActionKind.NOOP:
                trial = copy.deepcopy(catalog)
                moved = space.apply(trial, int(index), sim.topology.rtt).bytes_moved
                context = shards[action.fragment]
                if action.kind is ActionKind.SPLIT:
                    # A split alone changes no latency. Its worth is what the
                    # two halves could each gain over the whole.
                    after = copy.copy(sim)
                    after.catalog = trial
                    f = action.fragment
                    priced = (priced_net(after, 1.0)[f:f + 2].max(axis=1).sum() - net[f].max())
                    lagged = [demand_gain(sim, trial, w)[f:f + 2].max(axis=1).sum() - g[f].max()
                              for w, g in zip(past, gains)]
                else:
                    saving = [b - _placement_cost(sim, trial, w, moved)
                              for b, w in zip(base, (window, previous))]
                    to[action.region] = 1
                    distance = rtt[action.region]
                    priced = net[action.fragment, action.region]
                    lagged = [g[action.fragment, action.region] for g in gains]
            savings.append(saving[0])
            row = [[20 * saving[0], 20 * saving[1], 20 * priced],
                   kind, to, distance, context, cluster]
            if self.lags:
                charge = moved / (sim.cfg.catalog.dataset_bytes * weights.migration_scale_fraction)
                row.append([*(20 * g for g in lagged), weights.w_migration * charge,
                            weights.w_migration, *shift])
            rows.append(np.concatenate(row))
        return actions, np.array(savings, np.float32), np.array(rows, np.float32)


def fork(sim: ClusterSimulator) -> ClusterSimulator:
    """A copy that can be stepped without touching ``sim``. The workload is shared."""
    out = copy.copy(sim)
    out.catalog = copy.deepcopy(sim.catalog)
    return out


def lookahead_savings(sim: ClusterSimulator, actions: np.ndarray, windows: int,
                      horizon: float = 1.0) -> np.ndarray:
    """Cost each action saves against doing nothing, over ``windows`` windows.

    After the action, the priced-follow rule plays the rest at ``horizon``. Reads the true
    future demand: for training labels only, never for acting.
    """
    rule = PricedFollowPolicy(sim.action_space, horizon=horizon)

    def window_cost(s: ClusterSimulator) -> float:
        r = s.last
        return _cost(s.cfg, r.cost.mean_latency_ms, r.bytes_moved, r.cost.load_imbalance)

    totals = []
    for index in actions:
        trial = fork(sim)
        trial.step(int(index))
        total = window_cost(trial)
        for _ in range(windows - 1):
            if trial.last.done:
                break
            rule.reset()
            trial.step(rule.act(trial))
            total += window_cost(trial)
        totals.append(total)
    totals = np.array(totals, np.float32)
    return totals[list(actions).index(sim.action_space.noop_index)] - totals


class LookaheadPolicy:
    """Mean of a few networks, plus a margin that data movement must clear.

    The margin is the least predicted saving for which a shard is copied or
    split. Without it the policy takes the largest of about a hundred noisy
    predictions and moves data for savings that are not there. It is chosen on
    validation seeds and saved with the weights.

    ``margin_per_shift`` adds to it in proportion to how far demand has moved
    over the last eight windows (:func:`_shift`, 0 to 1), so an agent with lags
    asks for more before it moves data when demand is less steady.
    """

    def __init__(self, networks: list[dict[str, np.ndarray]], margin: float,
                 allow_split: bool = True, lags: tuple[int, ...] = (),
                 margin_per_shift: float = 0.0) -> None:
        self.margin_per_shift = float(margin_per_shift)
        self.networks, self.margin, self.allow_split = networks, float(margin), allow_split
        self.lags = tuple(int(k) for k in lags)
        self._features: ActionFeatures | None = None
        self._for = None

    @classmethod
    def load(cls, path: str | Path, *, margin: float | None = None,
             allow_split: bool = True) -> "LookaheadPolicy":
        with np.load(path, allow_pickle=False) as z:
            n = int(z["n_networks"])
            nets = [{k: z[f"{i}.{k}"] for k in ("mean", "std", "w0", "b0", "w1", "b1", "w2", "b2")}
                    for i in range(n)]
            return cls(nets, float(z["margin"]) if margin is None else margin, allow_split,
                       lags=tuple(z["lags"]) if "lags" in z else (),
                       margin_per_shift=float(z["margin_per_shift"])
                       if "margin_per_shift" in z and margin is None else 0.0)

    def save(self, path: str | Path) -> None:
        np.savez_compressed(path, n_networks=len(self.networks), margin=self.margin,
                            margin_per_shift=self.margin_per_shift,
                            lags=np.array(self.lags, int),
                            **{f"{i}.{k}": v for i, net in enumerate(self.networks)
                               for k, v in net.items()})

    def reset(self) -> None:
        return None

    def scores(self, savings: np.ndarray, rows: np.ndarray) -> np.ndarray:
        """Predicted saving of each action, before the margin."""
        out = np.zeros(len(rows), np.float32)
        for n in self.networks:
            x = (rows - n["mean"]) / n["std"]
            for i in (0, 1):
                x = np.maximum(x @ n[f"w{i}"].T + n[f"b{i}"], 0.0)
            out += (x @ n["w2"].T + n["b2"])[:, 0]
        return out / len(self.networks) + PRIOR_SCALE * savings

    def choose(self, space, actions: np.ndarray, savings: np.ndarray, rows: np.ndarray) -> int:
        q = self.scores(savings, rows) - TIE * (actions != space.noop_index)
        kinds = np.array([space.decode(int(a)).kind for a in actions])
        margin = self.margin
        if self.margin_per_shift:           # the row ends with one shift per lag after the first
            margin += self.margin_per_shift * float(rows[0, self.lags[1:].index(8) - len(self.lags) + 1])
        q = q - margin * np.isin(kinds, (ActionKind.MOVE_REPLICA_TO, ActionKind.SPLIT))
        if not self.allow_split:
            q = np.where(kinds == ActionKind.SPLIT, -np.inf, q)
        return int(actions[q.argmax()])

    def act(self, sim) -> int:
        if self._for is not sim.topology:
            self._features, self._for = ActionFeatures(sim.cfg, sim.topology, self.lags), sim.topology
        return self.choose(sim.action_space, *self._features(sim))
