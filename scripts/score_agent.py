#!/usr/bin/env python3
"""Score the placement agent on speed, accuracy, fragmentation and latency.

    python scripts/score_agent.py                                  # the recorded agent
    python scripts/score_agent.py --agent new.npz --against results/recorded/lookahead-adaptive.npz
    python scripts/score_agent.py --agent new.npz --split test --out results/recorded/x.csv

A case is one workload seed at one volatility, a full episode of 200 windows.
Every agent plays the same cases, so comparisons are paired.

latency         mean request latency, ms.
accuracy        every tenth window, all actions are played 24 windows forward on
                the true future demand, the rule acting after them. Accuracy is
                the share of the best action's saving that the agent's own choice
                captures. 100% would need to know the future.
fragmentation   how much the agent's cost rises when it may not split, in percent.
speed           median time to choose one action, ms, on one core, measured with
                nothing else running and the two agents taking turns.

``score`` is 100 for the reference agent. It is a weighted geometric mean of the
four, each as a ratio to the reference (latency 0.45, accuracy 0.33, fragmentation
0.2, speed 0.02: a window lasts far longer than any of these decisions, so twice
as slow costs 1.4 points). ``cost`` is the paper's
objective, latency plus data moved plus imbalance. It is not in the score. It is
the check on it: a change that raises cost is refused whatever it scores, so
latency cannot be bought with data movement.

Splits: ``climb`` picks changes, ``check`` confirms each one (the project's tuning
seeds), ``test`` is for one final run. scripts/hill_climb.py uses the first two.
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fragalloc.actions import ActionKind  # noqa: E402
from fragalloc.agent.lookahead import LookaheadPolicy, _cost, lookahead_savings  # noqa: E402
from fragalloc.batch import DemandCache  # noqa: E402
from fragalloc.config import FragAllocConfig  # noqa: E402
from fragalloc.simulator import ClusterSimulator  # noqa: E402

REFERENCE = ROOT / "results" / "recorded" / "lookahead-adaptive.npz"
VOLATILITIES = (0.5, 1.0, 2.0, 4.0)
#: Networks train on seeds 10000 to 19999. 20000 to 20005 chose the forecast.
SPLITS = {"climb": range(20_100, 20_116), "check": range(1000, 1016), "test": range(7000, 7032)}
WEIGHTS = {"latency": 0.45, "accuracy": 0.33, "fragmentation": 0.2, "speed": 0.02}
LOOK, EVERY = 24, 10


#: The rule's horizon on recorded page views, as in scripts/train_lookahead.py.
TRACE_HORIZON = 12.0


def rollout_horizon(volatility: float | str) -> float:
    """As in scripts/train_lookahead.py."""
    if isinstance(volatility, tuple):
        volatility = volatility[0]
    if isinstance(volatility, str):
        return TRACE_HORIZON
    return 16.0 if volatility <= 1.2 else 4.0 if volatility <= 2.0 else 1.0


def config(volatility: float | str) -> FragAllocConfig:
    """The synthetic workload at a volatility, or the recorded one in a trace file.

    A pair ``(volatility, weight)`` also sets the migration weight."""
    cfg = FragAllocConfig()
    if isinstance(volatility, tuple):
        volatility, weight = volatility
        cfg = cfg.evolve(reward=replace(cfg.reward, w_migration=weight))
    workload = (replace(cfg.workload, trace=volatility) if isinstance(volatility, str)
                else replace(cfg.workload, volatility=volatility))
    return cfg.evolve(workload=workload,
                      cost=replace(cfg.cost, read_consistency="primary_only"))


def build(spec: dict) -> LookaheadPolicy:
    """``{"weights": path, **knobs}``: ``networks`` (how many to keep) or any setting of the policy."""
    policy = LookaheadPolicy.load(spec["weights"])
    for k, v in spec.items():
        if k == "networks":
            policy.networks = policy.networks[:int(v)]
        elif k != "weights":
            if not hasattr(policy, k):
                raise ValueError(f"unknown knob {k}")
            setattr(policy, k, v)
    return policy


def episode(job) -> dict:
    """One case. ``splits`` False blocks splitting; ``accuracy`` False skips that check."""
    spec, volatility, seed, splits, accuracy = job
    policy, cfg = build(spec), config(volatility)
    policy.allow_split = splits
    sim = ClusterSimulator(cfg)
    sim.reset(seed=seed)
    cache, first = DemandCache(sim.generator), sim.last
    ms, moved = [first.cost.mean_latency_ms], 0.0
    imbalance = [first.cost.load_imbalance]
    cost = [_cost(cfg, ms[0], 0.0, imbalance[0])]
    got = best = 0.0
    kinds = dict.fromkeys(ActionKind, 0)
    while not sim.last.done:
        action = policy.act(sim)
        if accuracy and sim.last.step_index % EVERY == 0:
            actions = np.flatnonzero(sim.action_space.applicable_mask(sim.catalog))
            saved = lookahead_savings(sim, actions, LOOK, rollout_horizon(volatility), cache)
            got += float(saved[list(actions).index(action)])
            best += float(saved.max())
        kinds[sim.action_space.decode(action).kind] += 1
        r = sim.step(action)
        ms.append(r.cost.mean_latency_ms)
        imbalance.append(r.cost.load_imbalance)
        moved += r.bytes_moved
        cost.append(_cost(cfg, ms[-1], r.bytes_moved, imbalance[-1]))
    return {"volatility": volatility, "seed": seed, "splits": splits, "cost": np.mean(cost),
            "latency_ms": np.mean(ms), "gb_moved": moved / 1e9, "imbalance": np.mean(imbalance),
            "shards": sim.catalog.n_fragments, "captured": got, "available": best,
            **{f"n_{k.name.lower()}": n for k, n in kinds.items()}}


def run(pool, spec: dict, seeds, *, blocked: bool = True, only_blocked: bool = False,
        accuracy: bool = True, volatilities=VOLATILITIES) -> pd.DataFrame:
    """One row per case, with the cost of the same case when splits are blocked."""
    modes = (False,) if only_blocked else (True, False) if blocked else (True,)
    jobs = [(spec, v, s, x, x and accuracy) for x in modes
            for v in volatilities for s in seeds]
    d = pd.DataFrame(pool.map(episode, jobs, chunksize=1))
    key = ["volatility", "seed"]
    if only_blocked:
        return d.set_index(key).sort_index()
    rows = d[d.splits].drop(columns="splits").set_index(key)
    if blocked:
        rows["cost_blocked"] = d[~d.splits].set_index(key).cost
    return rows.sort_index()


def decision_ms(specs: list[dict], seed: int = 20_050, repeats: int = 25) -> list[float]:
    """Median decision time of each agent on the same states, taking turns."""
    policies, took = [build(s) for s in specs], [[] for _ in specs]
    driver = LookaheadPolicy.load(REFERENCE)
    for v in VOLATILITIES:
        sim = ClusterSimulator(config(v))
        sim.reset(seed=seed)
        for i in range(repeats * 4):
            if i % 4 == 0:
                for p, t in zip(policies, took):
                    start = time.perf_counter()
                    p.act(sim)
                    t.append(1e3 * (time.perf_counter() - start))
            sim.step(driver.act(sim))
    return [float(np.median(t)) for t in took]


def parts(rows: pd.DataFrame, ms: float) -> dict[str, float]:
    return {"latency": rows.latency_ms.mean(),
            "accuracy": 100 * rows.captured.sum() / rows.available.sum(),
            "fragmentation": 100 * (rows.cost_blocked.mean() / rows.cost.mean() - 1),
            "speed": ms, "cost": rows.cost.mean()}


def score(p: dict[str, float], ref: dict[str, float]) -> float:
    ratio = {"latency": ref["latency"] / p["latency"], "accuracy": p["accuracy"] / ref["accuracy"],
             "fragmentation": (100 + p["fragmentation"]) / (100 + ref["fragmentation"]),
             "speed": ref["speed"] / p["speed"]}
    return float(100 * np.exp(sum(w * np.log(ratio[k]) for k, w in WEIGHTS.items())))


def paired(a: pd.Series, b: pd.Series, n: int = 4000) -> tuple[float, float, float]:
    """Mean of ``a - b`` and its 95% interval over workload seeds, volatilities pooled."""
    d = (a - b).groupby("seed").mean().to_numpy()
    boot = np.random.default_rng(0).choice(d, (n, len(d))).mean(axis=1)
    return d.mean(), *np.quantile(boot, (0.025, 0.975))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--agent", default=str(REFERENCE))
    ap.add_argument("--against", default=str(REFERENCE))
    ap.add_argument("--split", choices=SPLITS, default="check")
    ap.add_argument("--workers", type=int, default=mp.cpu_count())
    ap.add_argument("--out", default=None, help="per-case CSV")
    a = ap.parse_args()
    specs = {"reference": {"weights": a.against}, "agent": {"weights": a.agent}}
    speeds = decision_ms(list(specs.values()))
    with mp.Pool(a.workers) as pool:
        rows = {k: run(pool, s, SPLITS[a.split]) for k, s in specs.items()}
    got = {k: parts(rows[k], ms) for k, ms in zip(rows, speeds)}
    table = pd.DataFrame(got).T
    table["score"] = [score(p, got["reference"]) for p in got.values()]
    print(table.round(3).to_string())
    print("\ncost by volatility, agent minus reference, 95% interval over seeds")
    for v in VOLATILITIES:
        x, y = (rows[k].xs(v) for k in ("agent", "reference"))
        m, lo, hi = paired(x.cost, y.cost)
        print(f"  {v:<4} {x.cost.mean():.4f} vs {y.cost.mean():.4f}  {m:+.4f} [{lo:+.4f}, {hi:+.4f}]"
              f"  lower on {(x.cost < y.cost).sum()} of {len(x)}; latency {x.latency_ms.mean():.1f}"
              f" vs {y.latency_ms.mean():.1f} ms; shards {x.shards.mean():.1f} vs {y.shards.mean():.1f}")
    m, lo, hi = paired(rows["agent"].cost, rows["reference"].cost)
    print(f"  all  {m:+.4f} [{lo:+.4f}, {hi:+.4f}]")
    if a.out:
        pd.concat(rows, names=["policy"]).reset_index().to_csv(a.out, index=False)


if __name__ == "__main__":
    main()
