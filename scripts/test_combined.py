#!/usr/bin/env python3
"""The combined agent's one test, on workloads no agent was chosen or trained on.

    python scripts/test_combined.py --trace wikipedia-hours-test2.npz --out results/recorded/combined-test.csv

Plan and result: docs/results-log.md, 24 December 2026.
"""

from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import sys
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_agent import ROOT, VOLATILITIES, config, paired  # noqa: E402

from fragalloc.agent.lookahead import LookaheadPolicy, _cost  # noqa: E402
from fragalloc.policies import CostAwarePolicy, FollowTrafficPolicy  # noqa: E402
from fragalloc.simulator import ClusterSimulator  # noqa: E402

AGENTS = {"combined": "lookahead-combined", "combined-nosplit": "lookahead-combined",
          "both": "lookahead-both", "adaptive": "lookahead-adaptive"}
#: The rule tuned for each workload in the earlier tests: (horizon, may split).
RULE = {0.5: (16, True), 1.0: (32, False), 2.0: (2, False), 4.0: (0.25, False)}
TRACE_RULE = (8, True)


def episode(job) -> dict:
    name, workload, seed = job
    sim = ClusterSimulator(config(workload))
    if name in AGENTS:
        policy = LookaheadPolicy.load(ROOT / "results" / "recorded" / f"{AGENTS[name]}.npz",
                                      allow_split=not name.endswith("nosplit"))
    elif name == "rule":
        horizon, split = RULE.get(workload, TRACE_RULE)
        policy = CostAwarePolicy(sim.action_space, horizon=horizon, allow_split=split)
    else:
        policy = FollowTrafficPolicy(sim.action_space)
    sim.reset(seed=seed)
    policy.reset()
    first = sim.last.cost
    ms, imbalance, moved = [first.mean_latency_ms], [first.load_imbalance], [0.0]
    while not sim.last.done:
        r = sim.step(policy.act(sim))
        ms.append(r.cost.mean_latency_ms)
        imbalance.append(r.cost.load_imbalance)
        moved.append(r.bytes_moved)
    cost = np.mean([_cost(sim.cfg, *x) for x in zip(ms, moved, imbalance)])
    return {"workload": "page views" if isinstance(workload, str) else f"{workload:g}", "seed": seed,
            "policy": name, "cost": cost, "latency_ms": np.mean(ms), "gb_moved": sum(moved) / 1e9,
            "shards": sim.catalog.n_fragments}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--trace", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--first-seed", type=int, default=9000)
    ap.add_argument("--seeds", type=int, default=32)
    ap.add_argument("--periods", type=int, default=None, help="recorded periods to play (all)")
    a = ap.parse_args()
    periods = a.periods or len(np.load(a.trace)["demand"])
    names = [*AGENTS, "rule", "follow"]
    jobs = [(n, a.trace, s) for s in range(periods) for n in names]
    jobs += [(n, v, s) for s in range(a.first_seed, a.first_seed + a.seeds) for v in VOLATILITIES for n in names]
    with mp.Pool() as pool:
        d = pd.DataFrame(pool.map(episode, jobs, chunksize=1))
    d.to_csv(a.out, index=False)
    print(d.pivot_table(index="workload", columns="policy", values="cost")[names].round(4).to_string())
    x = d.set_index(["policy", "workload", "seed"])
    for other in names[1:]:
        print(f"\ncombined minus {other}: cost, 95% interval")
        for w in [*sorted(d.workload.unique()), "synthetic"]:
            p, q = (x.loc[n].cost.reset_index() for n in ("combined", other))
            keep = p.workload.ne("page views") if w == "synthetic" else p.workload.eq(w)
            p, q = (t[keep].set_index(["workload", "seed"]).cost for t in (p, q))
            m, lo, hi = paired(p, q)
            by_seed = (p - q).groupby("seed").mean()
            print(f"  {w:<11}{m:+.4f} [{lo:+.4f}, {hi:+.4f}]  lower on {(by_seed < 0).sum()} of {len(by_seed)}")


if __name__ == "__main__":
    main()
