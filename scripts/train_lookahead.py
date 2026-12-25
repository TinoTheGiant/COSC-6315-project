"""Train the look-ahead agent (fragalloc.agent.lookahead).

    # 1. label states on training workloads (seeds 10000-19999), all cores
    python scripts/train_lookahead.py collect --states 24000 --out data1.npz [--policy agent.npz]
    # 2. fit three networks and save them with a margin
    python scripts/train_lookahead.py fit data1.npz data2.npz --margin 0.5 --out agent.npz
    # 3. choose the margin on validation seeds 1000-1015 only
    python scripts/run_experiment.py --policies aware0.25 lookahead --lookahead-model agent.npz ...

Repeat 1 and 2 with ``--policy`` set to the previous agent, so that later data
comes from the states the agent itself reaches. The 22 December agent took
these rounds; docs/results-log.md lists them.
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fragalloc.agent.lookahead import (  # noqa: E402
    LAGS, PLAN, PRIOR_SCALE, ActionFeatures, LookaheadPolicy, lookahead_savings)
from fragalloc.config import FragAllocConfig  # noqa: E402
from fragalloc.policies import PricedFollowPolicy  # noqa: E402
from fragalloc.simulator import ClusterSimulator  # noqa: E402

TRAIN_SEEDS = (10_000, 20_000)
#: Workloads held out of the gradient, to pick the epoch.
HOLDOUT = 50
#: Horizon of the rollout rule on recorded page views; best on validation weeks.
TRACE_HORIZON = 12.0


def rollout_horizon(volatility: float) -> float:
    """Horizon of the rule that plays out a rollout: slow drift makes a saving
    last longer. Near the best fixed horizons on validation seeds."""
    return 16.0 if volatility <= 1.2 else 4.0 if volatility <= 2.0 else 1.0


def tuned_horizon(volatility: float) -> float:
    """The same, read off the horizons that won the later tuning runs (docs/results-log.md)."""
    return 32.0 if volatility <= 0.7 else 16.0 if volatility <= 1.4 else 2.0 if volatility <= 2.8 else 0.5


def collect_worker(job) -> list[tuple]:
    worker, n_states, windows, volatility, policy_path, seed, trace, plan, hard, teacher = job
    rng = np.random.default_rng((seed, worker))
    adaptive = volatility is None
    policy = LookaheadPolicy.load(policy_path) if policy_path else LookaheadPolicy([], 0.0)
    episodes = len(np.load(trace)["starts"]) if trace else 0
    out = []
    while len(out) < n_states:
        cfg = FragAllocConfig()
        v = float(np.exp(rng.uniform(np.log(0.4), np.log(5.0)))) if adaptive else volatility
        w = (float(np.exp(rng.uniform(np.log(0.1), np.log(1.5))))
             if adaptive and rng.random() < 0.5 else cfg.reward.w_migration)
        if hard and rng.random() < 0.5:               # medium drift, dear moves: where the agent lost
            v, w = (float(np.exp(rng.uniform(*np.log(r)))) for r in ((1.4, 3.0), (0.3, 1.5)))
        cfg = cfg.evolve(workload=replace(cfg.workload, volatility=v, trace=trace or ""),
                         cost=replace(cfg.cost, read_consistency="primary_only"),
                         reward=replace(cfg.reward, w_migration=w))
        sim = ClusterSimulator(cfg)
        features = ActionFeatures(cfg, sim.topology, LAGS if adaptive else (), PLAN if plan else ())
        # The driver may be an agent without the plan columns; it gets its own view.
        own = features if policy.plan == features.plan else ActionFeatures(
            cfg, sim.topology, policy.lags, policy.plan)
        horizon = TRACE_HORIZON if trace else teacher(v) if adaptive else 1.0
        rule = PricedFollowPolicy(sim.action_space, horizon=horizon) if (
            adaptive and rng.random() < (0.3 if policy.networks else 0.7)) else None
        workload = int(rng.integers(episodes) if trace else rng.integers(*TRAIN_SEEDS))
        sim.reset(seed=workload)
        explore, greedy = rng.choice([0, .05, .2]), rng.choice([0, .3, .8])
        while not sim.last.done and len(out) < n_states:
            actions, savings, rows = own(sim)
            labels = None
            if rng.random() < 0.2:                    # neighbouring windows are near copies
                labels = lookahead_savings(sim, actions, windows, horizon)
                out.append((workload, savings, rows if own is features else features(sim)[2], labels))
            if rng.random() < explore:
                a = int(rng.choice(actions))
            elif labels is not None and rng.random() < greedy:
                a = int(actions[labels.argmax()])
            elif rule is not None:
                a = rule.act(sim)
            elif policy.networks:
                a = policy.choose(sim.action_space, actions, savings, rows)
            else:
                a = int(actions[(savings - 1e-6 * (actions != sim.action_space.noop_index)).argmax()])
            sim.step(a)
    return out


def collect(args) -> None:
    n = args.workers
    jobs = [(k, -(-args.states // n), args.windows, None if args.adaptive else args.volatility, args.policy, args.seed, args.trace, args.plan,
             args.hard, tuned_horizon if args.tuned_teacher else rollout_horizon)
            for k in range(n)]
    with mp.Pool(n) as pool:
        data = sum(pool.map(collect_worker, jobs), [])
    np.savez(args.out, workload=np.array([d[0] for d in data]),
             state=np.repeat(np.arange(len(data)), [len(d[1]) for d in data]),
             savings=np.concatenate([d[1] for d in data]), rows=np.concatenate([d[2] for d in data]),
             labels=np.concatenate([d[3] for d in data]))
    print(f"{len(data)} states -> {args.out}")


def fit_one(seed: int, state, workload, savings, rows, labels, epochs: int) -> dict:
    import torch as th
    from torch import nn

    th.manual_seed(seed)
    n = len(workload)
    ids = np.unique(workload)
    # Recorded episodes are numbered from 0, below the drawn ones: hold out some of each.
    held = np.isin(workload, ids[-HOLDOUT:] if ids[0] >= TRAIN_SEEDS[0]
                   else ids[np.linspace(0, len(ids) - 1, HOLDOUT).astype(int)])
    in_held = held[state]
    mean, std = rows[~in_held].mean(0), rows[~in_held].std(0) + 1e-2
    x, y = th.tensor((rows - mean) / std), th.tensor(labels)
    base, g, held_t = PRIOR_SCALE * th.tensor(savings), th.tensor(state), th.tensor(held)
    net = nn.Sequential(nn.Linear(x.shape[1], 256), nn.ReLU(), nn.Linear(256, 256), nn.ReLU(),
                        nn.Linear(256, 1))
    nn.init.zeros_(net[-1].weight)
    nn.init.zeros_(net[-1].bias)
    best = th.full((n,), -9.0).scatter_reduce(0, g, y, "amax")

    def regret(q) -> float:
        """Look-ahead cost lost by taking the top-scored action, held-out workloads."""
        top = th.full((n,), -99.0).scatter_reduce(0, g, q, "amax")
        w = (q >= top[g]).nonzero()[:, 0]
        r = th.zeros(n)
        r[g[w]] = best[g[w]] - y[w]
        return r[held_t].mean().item()

    train, batch = th.tensor(np.flatnonzero(~in_held)), 2048
    steps = max(1, len(train) // batch)
    opt = th.optim.AdamW(net.parameters(), 1e-3, weight_decay=0.02)
    sched = th.optim.lr_scheduler.OneCycleLR(opt, 2e-3, total_steps=epochs * steps)
    kept = (float("inf"), None)
    for epoch in range(epochs):
        order = train[th.randperm(len(train))]
        for k in range(steps):
            i = order[k * batch:(k + 1) * batch]
            # Getting the good actions right matters; how bad a bad one is does not.
            weight = th.exp(-(best[g[i]] - y[i]) / 0.15) + 0.1
            pred = net(x[i])[:, 0] + base[i]
            loss = (weight * nn.functional.huber_loss(pred, y[i], delta=0.1,
                                                      reduction="none")).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
        with th.no_grad():
            r = regret(th.cat([net(c)[:, 0] for c in x.split(65536)]) + base)
        if r < kept[0]:
            kept = (r, {k: v.clone().numpy() for k, v in net.state_dict().items()})
    print(f"network {seed}: regret {kept[0]:.4f}; one-window rule {regret(base):.4f}")
    w = kept[1]
    return {"mean": mean, "std": std, **{f"{a}{i}": w[f"{2 * i}.{b}"] for i in range(3)
                                         for a, b in (("w", "weight"), ("b", "bias"))}}


def fit(args) -> None:
    parts, offset, states = [np.load(f) for f in args.data], 0, []
    for z in parts:
        states.append(z["state"] + offset)
        offset += len(z["workload"])
    data = {k: np.concatenate([z[k] for z in parts])
            for k in ("workload", "savings", "rows", "labels")}
    nets = [fit_one(s, np.concatenate(states), epochs=args.epochs, **data)
            for s in range(args.networks)]
    adaptive, planned = {110: (0, 0), 121: (1, 0), 124: (1, 1)}[len(nets[0]["mean"])]
    LookaheadPolicy(nets, args.margin, lags=LAGS if adaptive else (),
                    plan=PLAN if planned else (), margin_per_shift=args.margin_per_shift).save(args.out)
    print(f"saved {args.out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--states", type=int, default=24_000)
    c.add_argument("--windows", type=int, default=10, help="look-ahead length")
    c.add_argument("--volatility", type=float, default=4.0)
    c.add_argument("--adaptive", action="store_true",
                   help="draw volatility (0.4 to 5) and migration weight (0.1 to 1.5) per episode")
    c.add_argument("--trace", default=None, help="replay this recorded workload (fragalloc.trace)")
    c.add_argument("--plan", action="store_true",
                   help="add what each action saves on a demand forecast (needs --adaptive)")
    c.add_argument("--hard", action="store_true",
                   help="draw half of the episodes at volatility 1.4 to 3 and weight 0.3 to 1.5")
    c.add_argument("--tuned-teacher", action="store_true", help="roll out with tuned_horizon")
    c.add_argument("--policy", default=None, help="agent .npz that drives the episodes")
    c.add_argument("--seed", type=int, default=0)
    c.add_argument("--workers", type=int, default=mp.cpu_count())
    c.add_argument("--out", required=True)
    f = sub.add_parser("fit")
    f.add_argument("data", nargs="+")
    f.add_argument("--networks", type=int, default=3)
    f.add_argument("--epochs", type=int, default=12)
    f.add_argument("--margin", type=float, default=0.5)
    f.add_argument("--margin-per-shift", type=float, default=0.0)
    f.add_argument("--out", required=True)
    a = ap.parse_args()
    (collect if a.cmd == "collect" else fit)(a)
