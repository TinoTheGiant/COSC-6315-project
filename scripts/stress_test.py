"""Do the policies keep their order when the simulator's assumptions change?

    python scripts/stress_test.py --seeds 32 --seed-start 5000 --out stress.csv \
        --policies static follow aware0.25 lookahead agent:PATH.zip:dqn1 ahead:PATH.npz:adaptive

(``ahead-nosplit:PATH.npz:NAME`` is the same agent with splits blocked.
``ahead-told0.3:PATH.npz:NAME`` is the agent told that the migration weight is
0.3 whatever it is charged, which shows whether it uses that input.)

One row per scenario, policy and seed. Each scenario changes one thing and no
policy is retrained:

base     the paper's simulator
gateway  multi-region commits cost one round from the gateway (CockroachDB's
         parallel commits), not two rounds from the cheapest participant
copyN    a replica move takes N windows to arrive (SlowCopySimulator)
volX     another volatility
wX       another migration weight
trace=F  demand replayed from the recorded workload F (seeds are its episodes)

``lease_moves`` and ``lease_reversals`` (a lease returning to a region it left
within three windows) let a price on lease moves be applied afterwards.
"""
from __future__ import annotations

import argparse
import copy
import multiprocessing as mp
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

sys.path[:0] = [str(Path(__file__).resolve().parent),
                str(Path(__file__).resolve().parent.parent / "src")]
import run_experiment as R  # noqa: E402
from fragalloc.config import FragAllocConfig  # noqa: E402
from fragalloc.policies import CostAwarePolicy, PricedFollowPolicy  # noqa: E402
from fragalloc.simulator import ClusterSimulator, SlowCopySimulator  # noqa: E402


#: Workload fields set for a whole run (--read-fraction, --txn-fraction, --txn-seed, --shuffle-angles).
MIX: dict[str, float] = {}
#: Shards at the start (--shards).
SHARDS: list[int] = []


def build(scenario: str, volatility: float, weight: float):
    cfg = FragAllocConfig()
    copies, trace = 0, ""
    if scenario.startswith("trace="):
        trace = scenario[6:]
    elif scenario.startswith("vol"):
        volatility = float(scenario[3:])
    elif scenario.startswith("w"):
        weight = float(scenario[1:])
    elif scenario.startswith("copy"):
        copies = int(scenario[4:])
    elif scenario not in ("base", "gateway"):
        raise SystemExit(f"unknown scenario {scenario}")
    if SHARDS:
        cfg = cfg.evolve(catalog=replace(cfg.catalog, initial_fragments=SHARDS[0]))
    cfg = cfg.evolve(
        workload=replace(cfg.workload, volatility=volatility, trace=trace, **MIX),
        cost=replace(cfg.cost, read_consistency="primary_only",
                     commit="gateway" if scenario == "gateway" else "best_participant"),
        reward=replace(cfg.reward, w_migration=weight))
    return cfg, (SlowCopySimulator(cfg, copies) if copies else ClusterSimulator(cfg))


class Told:
    """An agent that sees another migration weight than the one it is charged."""

    def __init__(self, policy, weight: float) -> None:
        self.policy, self.weight = policy, weight

    def reset(self) -> None:
        self.policy.reset()

    def act(self, sim) -> int:
        view = copy.copy(sim)
        view.cfg = sim.cfg.evolve(reward=replace(sim.cfg.reward, w_migration=self.weight))
        return self.policy.act(view)


def register(policy: str, cfg) -> str:
    if ":" not in policy:
        if policy.startswith("aware") and policy not in R.POLICY_FACTORIES:
            h, split = float(policy[5:].rstrip("s")), policy.endswith("s")
            R.POLICY_FACTORIES[policy] = lambda space, seed: CostAwarePolicy(
                space, horizon=h, allow_split=split)
        if policy.startswith("daily") and policy not in R.POLICY_FACTORIES:
            # daily<h>[s]x<k>: scores moves on the next k windows as they were a day earlier
            hd, k = policy[5:].split("x")
            R.POLICY_FACTORIES[policy] = lambda space, seed: CostAwarePolicy(
                space, horizon=float(hd.rstrip("s")), allow_split=hd.endswith("s"), ahead=int(k))
        if policy.startswith("priced") and policy not in R.POLICY_FACTORIES:
            hp = float(policy[6:])
            R.POLICY_FACTORIES[policy] = lambda space, seed: PricedFollowPolicy(space, horizon=hp)
        return policy
    kind, path, name = policy.split(":")
    if kind == "agent":
        from fragalloc.agent.policy import LearnedPolicy
        R.POLICY_FACTORIES[name] = lambda space, seed: LearnedPolicy(path, cfg)
    else:
        from fragalloc.agent.lookahead import LookaheadPolicy
        def load(space, seed):
            agent = LookaheadPolicy.load(path, allow_split=kind != "ahead-nosplit")
            told = kind.removeprefix("ahead-told")
            return Told(agent, float(told)) if told != kind else agent
        R.POLICY_FACTORIES[name] = load
    return name


def job(a) -> pd.DataFrame:
    scenario, policy, seed, volatility, weight = a
    import torch
    torch.set_num_threads(1)
    cfg, sim = build(scenario, volatility, weight)
    leases, episode = [], sim.step

    def step(index):
        before = sim.catalog.copy()
        out = episode(index)
        if len(before.primary) == len(sim.catalog.primary):
            for f in range(sim.catalog.n_fragments):
                if before.primary[f] != sim.catalog.primary[f]:
                    leases.append((sim._steps_taken, int(sim.catalog.boundaries[f]),
                                   int(before.primary[f]), int(sim.catalog.primary[f])))
        return out

    sim.step = step
    name = register(policy, cfg)
    d = R.summarize(R.run_episode(cfg, name, seed, sim=sim), cfg.cost.tail_percentile)
    reversals = sum(any(c == cell and src == to and 0 < t - s <= 3 for s, c, src, _ in leases)
                    for t, cell, _, to in leases)
    r = cfg.reward
    d["cost"] = (d.mean_latency_ms / r.latency_scale_ms + r.w_migration * d.gb_moved_total / 2000
                 + r.w_imbalance * d.load_imbalance)
    return d.assign(scenario=scenario, lease_moves=len(leases), lease_reversals=reversals)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenarios", nargs="+", default=["base", "gateway", "copy1", "copy3"])
    ap.add_argument("--policies", nargs="+", default=["static", "follow", "aware0.25", "lookahead"])
    ap.add_argument("--seeds", type=int, default=8)
    ap.add_argument("--seed-start", type=int, default=1000)
    ap.add_argument("--volatility", type=float, default=4.0)
    ap.add_argument("--w-migration", type=float, default=0.30)
    ap.add_argument("--read-fraction", type=float, help="reads among single-key operations (0.8)")
    ap.add_argument("--txn-fraction", type=float, help="multi-key transactions among all (0.2)")
    ap.add_argument("--txn-seed", type=int, help="draw a trace's transactions from this seed and the episode")
    ap.add_argument("--shuffle-angles", action="store_true", default=None,
                    help="synthetic demand whose neighboring cells are unrelated")
    ap.add_argument("--shards", type=int, help="equal shards at the start (6)")
    ap.add_argument("--workers", type=int, default=mp.cpu_count())
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    # Set before the workers start, so they inherit it.
    MIX.update({k: v for k in ("read_fraction", "txn_fraction", "txn_seed", "shuffle_angles")
                if (v := getattr(a, k)) is not None})
    if a.shards:
        SHARDS.append(a.shards)
    jobs = [(c, p, s, a.volatility, a.w_migration) for c in a.scenarios for p in a.policies
            for s in range(a.seed_start, a.seed_start + a.seeds)]
    with mp.Pool(a.workers) as pool:
        out = pd.concat(pool.imap_unordered(job, jobs), ignore_index=True)
    out = out.sort_values(["scenario", "policy", "seed"])
    out.to_csv(a.out, index=False)
    print(out.groupby(["scenario", "policy"])[
        ["cost", "mean_latency_ms", "gb_moved_total", "lease_moves", "lease_reversals",
         "final_fragments"]].mean().round(3).to_string())


if __name__ == "__main__":
    main()
