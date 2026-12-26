"""Run one policy for one episode on the cluster (harness piece 4).

The same policies as the simulator's evaluation, on CockroachDB: static
(never acts), random (uniform over the legal actions), follow (the
traffic-following heuristic, unchanged), lion (the Lion-style co-location
rebalancer, unchanged), crdb (never acts, with CockroachDB's own lease and
replica rebalancing switched back on: what the database does by itself,
ADR-0021), aware (the cost-aware lease rule), lookahead, adaptive, both or combined (look-ahead
agents), dqn1 to dqn4 (the published learner seeds), or agent (a saved model, loaded with
the simulator's own spaces and selection rule). One row per step: the action,
the executor's outcome, measured latency, data moved, imbalance, reward, and
how long the step took, which is what decides whether 200-window episodes fit
between classes.

Usage:
    python scripts/cluster_episode.py --policy static --windows 5 --transactions 200
    python scripts/cluster_episode.py --policy agent --model results/models/X/best_model.zip
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from fragalloc.config import FragAllocConfig                     # noqa: E402
from fragalloc.harness.driver import port_connector               # noqa: E402
from fragalloc.harness.cluster import freeze_rebalancer, release_rebalancer  # noqa: E402
from fragalloc.harness.env import ClusterFragAllocEnv, bytes_added  # noqa: E402
from fragalloc.harness.placement import PsycopgSql, resolve_stores  # noqa: E402
from fragalloc.policies import CostAwarePolicy, FollowTrafficPolicy, LionStylePolicy  # noqa: E402

RESULTS = Path(__file__).resolve().parent.parent / "results"
#: Look-ahead agents stored in the repository.
LOOKAHEAD_WEIGHTS = {"lookahead": RESULTS / "recorded" / "lookahead-v4.npz",
                     "adaptive": RESULTS / "recorded" / "lookahead-adaptive.npz",
                     "both": RESULTS / "recorded" / "lookahead-both.npz",
                     # The same training repeated twice with other data.
                     "repeat2": RESULTS / "recorded" / "lookahead-both-r2.npz",
                     "repeat3": RESULTS / "recorded" / "lookahead-both-r3.npz",
                     "combined": RESULTS / "recorded" / "lookahead-combined.npz"}
#: The cost-aware rule at the horizon chosen on validation seeds for volatility
#: 4, for volatility 1 and for the recorded page views (docs/results-log.md).
AWARE_HORIZON = {"aware": 0.25, "aware32": 32, "aware8s": 8}   # s: may split
#: The rule that scores moves on the next hours as they were a day earlier: (horizon, hours).
DAILY = {"daily": (16, 4)}
#: The four published DQN learner seeds, so one job can run them all.
PUBLISHED_AGENTS = {f"dqn{i}": f"archive/{run}/*/best_model.zip" for i, run in
                    enumerate((43674067630, 44223156822, 44223258603, 44223466130), 1)}


def simulator_view(env: ClusterFragAllocEnv) -> SimpleNamespace:
    """The cluster's state under the attribute names policies read on the simulator.

    Placement is the one read back from CockroachDB and cost is measured. A
    policy that scores moves with the cost model does so on that placement.
    """
    return SimpleNamespace(
        cfg=env.cfg, topology=env.topology, action_space=env.space,
        catalog=env.catalog, generator=env.generator, window_index=env._t,
        churn_history=env.churn, progress=env.progress,
        last=SimpleNamespace(window=env._window, cost=env._last_cost))


def chooser(name: str, env: ClusterFragAllocEnv, model_path: str | None, seed: int):
    space = env.space
    if name in ("static", "crdb"):
        return lambda obs: space.noop_index
    if name == "random":
        rng = np.random.default_rng(seed)
        return lambda obs: int(rng.choice(np.flatnonzero(env.action_masks())))
    if name == "follow":
        follow = FollowTrafficPolicy(space)
        # The heuristic reads catalogue, RTT and the current window; give it the
        # cluster's, through the attributes it reads on the simulator.
        return lambda obs: follow.act(SimpleNamespace(
            catalog=env.catalog, topology=env.topology,
            last=SimpleNamespace(window=env._window)))
    if name == "lion":
        lion = LionStylePolicy(space)
        return lambda obs: lion.act(SimpleNamespace(
            catalog=env.catalog, generator=env.generator,
            last=SimpleNamespace(window=env._window)))
    if name in AWARE_HORIZON:
        aware = CostAwarePolicy(space, horizon=AWARE_HORIZON[name],
                                allow_split=name.endswith("s"))
        return lambda obs: aware.act(simulator_view(env))
    if name in DAILY:
        h, ahead = DAILY[name]
        daily = CostAwarePolicy(space, horizon=h, allow_split=True, ahead=ahead)
        return lambda obs: daily.act(simulator_view(env))
    if name.removesuffix("-nosplit") in LOOKAHEAD_WEIGHTS:
        from fragalloc.agent.lookahead import LookaheadPolicy
        ahead = LookaheadPolicy.load(LOOKAHEAD_WEIGHTS[name.removesuffix("-nosplit")],
                                     allow_split=not name.endswith("-nosplit"))
        return lambda obs: ahead.act(simulator_view(env))
    if name in PUBLISHED_AGENTS:
        name, model_path = "agent", str(next(RESULTS.glob(PUBLISHED_AGENTS[name])))
    if name == "agent":
        from fragalloc.agent.masked_dqn import MaskedDQN, resolve_eval_mode, select_action
        if not model_path:
            raise SystemExit("--policy agent needs --model")
        model = MaskedDQN.load(model_path, device="cpu")
        if model.observation_space != env.observation_space or \
                model.action_space != env.action_space:
            raise SystemExit("model spaces differ from the cluster's (ADR-0009 parity)")
        mode = resolve_eval_mode(model, "auto")
        return lambda obs: select_action(model, obs, env.action_masks(), space.noop_index, mode)
    raise SystemExit(f"unknown policy {name}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", choices=("static", "random", "follow", "lion", "crdb", *AWARE_HORIZON, *DAILY,
                                         "adaptive-nosplit", "both-nosplit", "combined-nosplit",
                                         *LOOKAHEAD_WEIGHTS, *PUBLISHED_AGENTS, "agent"),
                    default="static")
    ap.add_argument("--model", default=None)
    ap.add_argument("--seed", type=int, default=2000, help="workload seed (held-out range)")
    ap.add_argument("--windows", type=int, default=5)
    ap.add_argument("--transactions", type=int, default=200, help="N per step (measure_n.py)")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--replicas", type=int, default=None)
    ap.add_argument("--read-consistency", choices=("primary_only", "nearest_replica"),
                    default=None)
    ap.add_argument("--volatility", type=float, default=None)
    ap.add_argument("--trace", default="",
                    help="recorded demand to replay (src/fragalloc/trace.py); the seed picks the episode")
    ap.add_argument("--txn-seed", type=int, default=0,
                    help="draw the recorded workload's transactions from this seed and the episode")
    ap.add_argument("--refusal-wait", type=int, default=0,
                    help="windows for which a refused action is not tried again (0: no memory)")
    ap.add_argument("--wake-tries", type=int, default=0,
                    help="retries of a lease move refused for want of Raft leadership")
    ap.add_argument("--port", type=int, default=26257)
    ap.add_argument("--out", default="results/cluster_episode.csv")
    args = ap.parse_args()

    cfg = FragAllocConfig()
    cfg = cfg.evolve(episode=replace(cfg.episode, windows_per_episode=args.windows))
    if args.replicas and args.replicas != cfg.catalog.min_replicas:
        cfg = cfg.evolve(catalog=replace(cfg.catalog, min_replicas=args.replicas,
                                         max_replicas=args.replicas))
    if args.read_consistency:
        cfg = cfg.evolve(cost=replace(cfg.cost, read_consistency=args.read_consistency))
    if args.volatility is not None:
        cfg = cfg.evolve(workload=replace(cfg.workload, volatility=args.volatility))

    if args.trace:
        cfg = cfg.evolve(workload=replace(cfg.workload, trace=args.trace,
                                          txn_seed=args.txn_seed))

    sql = PsycopgSql.connect(port=args.port)
    stores = resolve_stores(sql, cfg.topology.region_names)
    env = ClusterFragAllocEnv(cfg, sql, stores, port_connector(args.port),
                              n_transactions=args.transactions, concurrency=args.concurrency,
                              refusal_wait=args.refusal_wait,
                              executor_kwargs={"wake_tries": args.wake_tries})
    choose = chooser(args.policy, env, args.model, args.seed)

    t0 = time.monotonic()
    obs, info = env.reset(seed=args.seed)
    print(f"reset in {time.monotonic() - t0:.0f} s; {args.policy}, seed {args.seed}, "
          f"N={args.transactions}, reads {env.read_mode}")
    crdb = args.policy == "crdb"
    if crdb:
        # The table is placed and measured once with the rebalancer frozen,
        # exactly as for every other policy; only then does the database
        # take over. Re-frozen in ``finally`` so later episodes are unaffected.
        release_rebalancer(sql)
        print("rebalancer released: CockroachDB places leases and replicas from here")
    rows = []
    try:
        for i in range(args.windows):
            a = choose(obs)
            t = time.monotonic()
            before = env.catalog
            obs, r, _, trunc, info = env.step(a)
            after = env.catalog
            # Physical data copied this step, whoever copied it. Splits change
            # boundaries, and then the executor's account is the only one.
            same = np.array_equal(before.boundaries, after.boundaries)
            observed = bytes_added(before, after) / 1e9 if same else info["bytes_moved"] / 1e9
            lease_moves = int((before.primary != after.primary).sum()) if same else -1
            row = {"step": i, "window": info["window"], "action": env.space.describe(a),
                   "outcome": info["outcome"], "detail": info["detail"], "mean_ms": info["mean_latency_ms"],
                   "p95_ms": info["tail_latency_ms"],
                   # crdb never acts, so what it moved is what the database moved.
                   "gb_moved": observed if crdb else info["bytes_moved"] / 1e9,
                   "gb_observed": observed, "lease_changes": lease_moves,
                   "imbalance": info["load_imbalance"], "reward": r,
                   "executor_s": info["step_seconds"], "drive_s": info["drive"]["wall_s"],
                   "step_s": time.monotonic() - t, "retries": info["drive"]["retries"],
                   "failures": info["drive"]["failures"], "suspect": info["suspect"],
                   "divergences": len(info["divergences"])}
            rows.append(row)
            print(f"  {i:>3} {row['action']:<28} {row['outcome']:<9} mean {row['mean_ms']:7.1f} "
                  f"p95 {row['p95_ms']:7.1f} ms  reward {r:7.3f}  step {row['step_s']:5.1f} s"
                  + ("  SUSPECT" if row["suspect"] else ""))
            if row["outcome"] == "rejected":
                # The cluster's own words: a refusal is a finding, not noise.
                print(f"        refused: {str(row['detail'])[:300]}")
            if trunc:
                break
    finally:
        if crdb:
            freeze_rebalancer(sql)
        env.close()

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    summary = {
        "policy": args.policy, "refusal_wait": args.refusal_wait,
        "wake_tries": args.wake_tries,
        "trace": Path(args.trace).stem, "txn_seed": args.txn_seed,
        "volatility": cfg.workload.volatility, "seed": args.seed, "steps": len(rows),
        "mean_latency_ms": statistics.fmean(r["mean_ms"] for r in rows),
        "gb_moved_total": sum(r["gb_moved"] for r in rows),
        "gb_observed_total": sum(r["gb_observed"] for r in rows),
        "lease_changes_total": sum(max(0, r["lease_changes"]) for r in rows),
        "mean_p95_ms": statistics.fmean(r["p95_ms"] for r in rows),
        "mean_step_s": statistics.fmean(r["step_s"] for r in rows),
        "mean_imbalance": statistics.fmean(r["imbalance"] for r in rows),
        "suspect_steps": sum(r["suspect"] for r in rows),
        "refused_steps": sum(r["outcome"] == "rejected" for r in rows),
        "woken_steps": sum("waking" in str(r["detail"]) for r in rows),
        "divergent_steps": sum(r["divergences"] > 0 for r in rows),
    }
    # The project's objective at w = 0.30 (scripts/score_objective.cost), on
    # measured latency. Comparable across policies run with the same settings.
    summary["cost_w030"] = (summary["mean_latency_ms"] / 100.0
                            + 0.30 * summary["gb_moved_total"] / 2000.0
                            + 0.10 * summary["mean_imbalance"])
    Path(args.out).with_suffix(".json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    # Under crdb a "divergence" is the database moving data, which is the point
    # of the baseline, not a harness fault; it is reported, not failed.
    ok = summary["suspect_steps"] == 0 and (crdb or summary["divergent_steps"] == 0)
    print("VERDICT:", "PASS, the cluster ran as an environment end to end."
          if ok else "CHECK, suspect or divergent steps above.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
