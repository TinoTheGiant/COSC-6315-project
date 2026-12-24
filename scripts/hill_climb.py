#!/usr/bin/env python3
"""Improve the placement agent one change at a time, keeping what scores better.

    python scripts/hill_climb.py --weights a.npz b.npz --out results/hillclimb/run1
    python scripts/hill_climb.py --out results/hillclimb/run1        # carry on after a stop

The method is the claude-api skill's eval hill climb, applied to this agent
instead of a language model: a fixed eval (scripts/score_agent.py), one change per
round, every round on disk, separate workloads for choosing and for confirming,
and a stop when a whole pass brings nothing. No model API is called.

A round:
1. Change one setting of the best agent so far by one step.
2. Play the ``climb`` workloads. Go on only if the score rises and neither the
   cost nor any single part gets worse than its tolerance.
3. Play the ``check`` workloads, which had no say in step 2. Keep the change only
   if the score rises there too and cost does not.

The ``test`` workloads are never touched here. Run the winner on them once, with
``scripts/score_agent.py --split test``: only that number is a result.

Files: ``rounds.csv`` (every round, kept or not), ``state.json`` (the best settings
and what has been tried, enough to resume), ``best.npz`` (the winner, ready to load).
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score_agent import (  # noqa: E402
    REFERENCE, SPLITS, build, decision_ms, paired, parts, run, score)

#: Every setting the climb may change, and the values it may take. A step is one
#: place up or down; ``weights`` may jump to any of the trainings given.
LADDERS = {
    "margin": [0.0, 0.05, 0.1, 0.2, 0.3, 0.45],
    "margin_per_shift": [0.0, 0.15, 0.3, 0.45, 0.6, 0.7, 0.85, 1.0, 1.3],
    "split_share": [0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0],
    "lease_margin": [0.0, 0.01, 0.02, 0.04, 0.08],
    "networks": [1, 2, 3, 4, 6, 9, 12, 18],
}
#: How much worse one part may get in exchange for a better score.
TOLERANCE = {"latency": 0.5, "accuracy": 1.0, "fragmentation": 0.5}
#: A smaller rise than this on the climb workloads is not worth a check.
LEAST_GAIN = 0.1


def steps(best: dict, weights: list[str], sizes: dict[str, int]) -> list[dict]:
    """Every agent one change away from ``best``."""
    out = [{**best, "weights": w, "networks": min(best["networks"], sizes[w])}
           for w in weights if w != best["weights"]]
    for knob, ladder in LADDERS.items():
        if knob == "networks":
            ladder = [n for n in ladder if n <= sizes[best["weights"]]]
        at = int(np.argmin([abs(x - best[knob]) for x in ladder]))
        out += [{**best, knob: ladder[i]} for i in (at - 1, at + 1)
                if 0 <= i < len(ladder) and ladder[i] != best[knob]]
    return out


def refusal(new: dict, old: dict, ref: dict, least: float) -> str:
    """Why ``new`` should not replace ``old``, or an empty string."""
    if new["cost"] > old["cost"]:
        return "cost rose"
    if score(new, ref) < score(old, ref) + least:
        return "score did not rise"
    worse = {"latency": new["latency"] - old["latency"], "accuracy": old["accuracy"] - new["accuracy"],
             "fragmentation": old["fragmentation"] - new["fragmentation"]}
    bad = [k for k, v in worse.items() if v > TOLERANCE[k]]
    return f"{', '.join(bad)} got worse" if bad else ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--weights", nargs="*", default=[], help="trainings to choose from")
    ap.add_argument("--out", required=True)
    ap.add_argument("--rounds", type=int, default=60, help="most rounds in this call")
    ap.add_argument("--seed", type=int, default=0, help="order in which steps are tried")
    ap.add_argument("--workers", type=int, default=mp.cpu_count())
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    state_file, log_file = out / "state.json", out / "rounds.csv"

    with mp.Pool(a.workers) as pool:
        def measure(spec: dict, split: str, ms: float) -> tuple[pd.DataFrame, dict]:
            rows = run(pool, spec, SPLITS[split])
            return rows, parts(rows, ms)

        def start(path: str) -> dict:
            p = build({"weights": path})
            return {"weights": path, "networks": len(p.networks), "margin": p.margin,
                    "margin_per_shift": p.margin_per_shift, "split_share": p.split_share,
                    "lease_margin": p.lease_margin}

        if state_file.exists():
            state = json.loads(state_file.read_text())
        else:
            first = start(str(REFERENCE))
            state = {"reference": first, "best": first, "weights": [str(REFERENCE)],
                     "tried": [], "round": 0}
        state["weights"] += [w for w in a.weights if w not in state["weights"]]
        sizes = {w: len(build({"weights": w}).networks) for w in state["weights"]}
        log = pd.read_csv(log_file).to_dict("records") if log_file.exists() else []
        rng = np.random.default_rng(a.seed + state["round"])

        ms = decision_ms([state["reference"], state["best"]])
        ref = {s: measure(state["reference"], s, ms[0])[1] for s in ("climb", "check")}
        best = {s: measure(state["best"], s, ms[1]) for s in ("climb", "check")}

        for _ in range(a.rounds):
            untried = [s for s in steps(state["best"], state["weights"], sizes)
                       if json.dumps(s, sort_keys=True) not in state["tried"]]
            if not untried:
                print("no step left to try: every single change from the best was refused")
                break
            new = untried[int(rng.integers(len(untried)))]
            change = "; ".join(f"{k} {Path(str(state['best'][k])).name} -> {Path(str(v)).name}"
                               for k, v in new.items() if v != state["best"][k])
            state["round"] += 1
            state["tried"].append(json.dumps(new, sort_keys=True))
            # Timed beside the reference, so a busy machine slows both alike.
            r_ms, n_ms = decision_ms([state["reference"], new])
            n_ms *= ref["climb"]["speed"] / r_ms
            row = {"round": state["round"], "change": change}
            why, seen = "", {}
            for split, least in (("climb", LEAST_GAIN), ("check", 0.0)):
                seen[split] = measure(new, split, n_ms)
                p = seen[split][1]
                m, lo, hi = paired(seen[split][0].cost, best[split][0].cost)
                row |= {f"{split}_{k}": round(v, 4) for k, v in p.items()}
                row |= {f"{split}_score": round(score(p, ref[split]), 3),
                        f"{split}_cost_change": round(m, 5), f"{split}_low": round(lo, 5),
                        f"{split}_high": round(hi, 5)}
                why = refusal(p, best[split][1], ref[split], least)
                if why:
                    why = f"{split}: {why}"
                    break
            row |= {"kept": not why, "why": why or "kept"}
            if not why:
                state["best"], best = new, seen
                winner = build(new)
                winner.save(out / "best.npz")
            log.append(row)
            pd.DataFrame(log).to_csv(log_file, index=False)
            state["scores"] = {s: score(best[s][1], ref[s]) for s in best}
            state_file.write_text(json.dumps(state, indent=1))
            print(f"{row['round']:>3} {change:<48} climb {row['climb_score']:7.2f} "
                  f"cost {row['climb_cost_change']:+.4f}  {row['why']}"
                  + (f"  check {row['check_score']:.2f}" if "check_score" in row else ""), flush=True)

        print("\nbest settings:", json.dumps(state["best"]))
        for s in ("climb", "check"):
            table = pd.DataFrame({"reference": ref[s], "best": best[s][1]}).T
            table["score"] = [100.0, score(best[s][1], ref[s])]
            print(f"\n{s}\n{table.round(3).to_string()}")


if __name__ == "__main__":
    main()
