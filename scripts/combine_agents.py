#!/usr/bin/env python3
"""Put the networks of several agents into one, and choose a setting on tuning data.

    python scripts/combine_agents.py --valid wikipedia-hours-valid.npz --out DIR \\
        --mix climbed+both=results/recorded/lookahead-climbed.npz,results/recorded/lookahead-both.npz

An agent scores an action by the mean of its networks, so agents trained on different
workloads can vote together. Networks without the forecast inputs ignore them.

Each candidate plays the validation periods of the recorded page views and synthetic
seeds 1000 to 1015 at four volatilities. The rule for choosing is the one used for
lookahead-both.npz: the lowest sum of the two mean costs. ``choices.csv`` is written
after every candidate. No test workload is touched.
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
from score_agent import SPLITS, VOLATILITIES, run  # noqa: E402

from fragalloc.agent.lookahead import LAGS, PLAN, LookaheadPolicy  # noqa: E402


def widen(net: dict) -> dict:
    """The same network with zero weight on the forecast columns, which precede the lag block."""
    if len(net["mean"]) == 124:
        return net
    at = len(net["mean"]) - 11

    def insert(a, value):
        new = np.full((*a.shape[:-1], len(PLAN)), value, a.dtype)
        return np.concatenate([a[..., :at], new, a[..., at:]], -1)
    return {**net, "mean": insert(net["mean"], 0), "std": insert(net["std"], 1), "w0": insert(net["w0"], 0)}


def mix(paths: list[str], margin_per_shift: float) -> LookaheadPolicy:
    agents = [LookaheadPolicy.load(p) for p in paths]
    nets = [n for a in agents for n in a.networks]
    planned = any(a.plan for a in agents)
    return LookaheadPolicy([widen(n) for n in nets] if planned else nets, 0.0, lags=LAGS,
                           plan=PLAN if planned else (), margin_per_shift=margin_per_shift)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mix", nargs="+", required=True, help="name=agent.npz[,agent.npz...]")
    ap.add_argument("--per-shift", nargs="+", type=float, default=[0.35, 0.5, 0.7])
    ap.add_argument("--valid", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=mp.cpu_count())
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    periods = range(len(np.load(a.valid)["demand"]))
    log = a.out / "choices.csv"
    rows = pd.read_csv(log).to_dict("records") if log.exists() else []
    done = {r["agent"] for r in rows}
    with mp.Pool(a.workers) as pool:
        for name, paths in (m.split("=") for m in a.mix):
            for per_shift in a.per_shift:
                label = f"{name}@{per_shift:g}"
                if label in done:
                    continue
                file = a.out / f"{label}.npz"
                mix(paths.split(","), per_shift).save(file)
                spec, quick = {"weights": str(file)}, {"blocked": False, "accuracy": False}
                real = run(pool, spec, periods, volatilities=(a.valid,), **quick).cost
                made = run(pool, spec, SPLITS["check"], **quick).cost
                by = made.groupby("volatility").mean()
                rows.append({"agent": label, "page_views": real.mean(),
                             **{f"synthetic_{v:g}": by[v] for v in VOLATILITIES},
                             "sum": real.mean() + made.mean()})
                pd.DataFrame(rows).to_csv(log, index=False)
                print(pd.DataFrame(rows[-1:]).round(4).to_string(index=False, header=len(rows) == 1), flush=True)


if __name__ == "__main__":
    main()
