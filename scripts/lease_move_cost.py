#!/usr/bin/env python3
"""What does a lease move cost on CockroachDB, beyond the change in placement?

    python scripts/lease_move_cost.py DIR...     # unpacked cluster-eval artifacts

Each recorded episode is replayed in the simulator with the same actions, a refused
one as no action. The measured latency of a window minus the simulated one is what the
simulator does not explain. Its difference between windows that start with a lease move
and windows without any move, within an episode, estimates the disturbance a move adds.
"""
import json
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from fragalloc.config import FragAllocConfig  # noqa: E402
from fragalloc.simulator import ClusterSimulator  # noqa: E402

rows = []
for d in sys.argv[1:]:
    for f in sorted(Path(d).glob("results/episode_*.csv")):
        meta, e = json.loads(f.with_suffix(".json").read_text()), pd.read_csv(f)
        cfg = FragAllocConfig()
        trace = meta.get("trace") or ""
        work = (replace(cfg.workload, trace=str(ROOT / "results/recorded" / f"{Path(trace).stem}.npz")) if trace
                else replace(cfg.workload, volatility=float(meta["volatility"])))
        sim = ClusterSimulator(cfg.evolve(workload=work, cost=replace(cfg.cost, read_consistency="primary_only")))
        sim.reset(seed=int(meta["seed"]))
        space = sim.action_space
        for r in e.itertuples():
            action = space.noop_index
            if r.outcome == "applied":
                action = next(k for k in range(space.n) if space.describe(k) == r.action)
            out = sim.step(action)
            rows.append({"run": Path(d).name, "policy": f.stem[8:], "trace": bool(trace), "step": r.step,
                         "kind": r.action.split("(")[0], "outcome": r.outcome, "measured": r.mean_ms,
                         "simulated": out.cost.mean_latency_ms, "p95": r.p95_ms, "gb": out.bytes_moved / 1e9})
d = pd.DataFrame(rows)
d["residual"] = d.measured - d.simulated
d["group"] = np.where(d.outcome != "applied", np.where(d.outcome == "no-op", "none", "refused"),
                      d.kind.str.lower())
d["episode"] = d.run + d.policy
print(f"{d.episode.nunique()} episodes, correlation of measured and simulated "
      f"{np.corrcoef(d.measured, d.simulated)[0, 1]:.3f}")
rng = np.random.default_rng(0)
for trace, part in d.groupby("trace"):
    means = part.pivot_table(index="episode", columns="group", values="residual", aggfunc="mean")
    counts = part.group.value_counts()
    for g in means.columns.drop("none"):
        x = (means[g] - means["none"]).dropna().to_numpy()
        boot = rng.choice(x, (10_000, len(x))).mean(1)
        print(f"{'page views' if trace else 'synthetic':<11}{g:<17}{counts[g]:>6} windows, {len(x):>3} episodes: "
              f"{x.mean():+7.1f} ms [{np.quantile(boot, .025):+.1f}, {np.quantile(boot, .975):+.1f}] against no action")
if len(sys.argv) > 1:
    d.to_csv(ROOT / "results" / "lease_windows.csv", index=False)
