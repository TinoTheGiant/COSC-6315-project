"""Paired differences quoted in the MCNA paper, with Student t 95% intervals, from results/recorded/.

    python scripts/paper_intervals.py
"""
from pathlib import Path

import numpy as np
import pandas as pd

R = Path(__file__).resolve().parent.parent / "results/recorded"
T = {8: 2.365, 12: 2.201, 16: 2.131, 31: 2.042, 32: 2.040, 43: 2.018, 63: 1.999, 75: 1.993}  # 97.5% points
K = "cost_w030"
read = lambda f: pd.read_csv(R / f"{f}.csv", comment="#")


def lead(d, a, b, cost="cost", key="seed"):
    t = d.pivot_table(index=key, columns="policy", values=cost)
    return (t[a] - t[b]).dropna(), t[b]


def show(name, x, ref=None):
    half = T[len(x)] * x.std(ddof=1) / len(x) ** 0.5
    share = "" if ref is None else f"  {100 * x.mean() / ref.mean():+.1f}%"
    print(f"{name:<44}{x.mean():+.3f} [{x.mean() - half:+.3f}, {x.mean() + half:+.3f}]  {(x < 0).sum()}/{len(x)}{share}")


both = lambda *p: tuple(pd.concat(z) for z in zip(*p))
s1 = lead(read("pageviews-test"), "both", "aware8s")
c = read("combined-test")
s2 = lead(c[c.workload == "page views"], "both", "rule")
last = read("last-round-test")
s3 = lead(last[(last.workload == "pv") & (last.w == 0.3)], "paper", "aware8s")
starts = lambda f: [str(x) for x in np.load(R / f)["starts"]]
print("Page views, simulator, first runs (transactions close to those of training): agent minus rule")
show("first 32", *s1), show("next 31", *s2), show("12 of 2023", *s3)
show("63 periods", *both(s1, s2)), show("75 periods", *both(s1, s2, s3)), show("the 43 later ones", *both(s2, s3))
# The cluster episodes are every fourth period of each set.
e1, e2 = list(range(0, 32, 4)), None
IDX = R / "pageviews-cluster-periods.csv"
if IDX.exists():
    i = pd.read_csv(IDX)
    e1, e2 = (list(i[i.set == k].episode) for k in ("test", "test2"))
    p1, p2 = [z.loc[e1] for z in s1], [z.loc[e2] for z in s2]
    show("first 8 of CockroachDB", *p1), show("second 8", *p2), show("the 16 run on CockroachDB", *both(p1, p2))
f, KEY = read("pageviews-fresh"), ["set", "seed"]
print("\nPage views, simulator, fresh transactions, 75 periods")
for x, y in (("both", "aware8s"), ("both", "follow"), ("daily16sx4", "both"), ("both-nosplit", "both"), ("aware8", "aware8s"),
             ("adaptive", "follow"), ("adaptive-nosplit", "adaptive"), ("repeat2", "aware8s"), ("repeat3", "aware8s")):
    show(f"{x} minus {y}", *lead(f, x, y, key=KEY))
MOVE = 4.4 / 200 / 100  # 4.4 ms in one of 200 windows, in units of cost
g = f.assign(cost=f.cost + MOVE * f.lease_moves)
show("both minus aware8s, lease moves charged", *lead(g, "both", "aware8s", key=KEY))
show("daily16sx4 minus both, lease moves charged", *lead(g, "daily16sx4", "both", key=KEY))
print("\nCockroachDB: agent minus")
e = read("cluster-daily")
for x, y in (("both", "aware8s"), ("daily", "both"), ("daily", "aware8s")):
    show(f"{x} minus {y}, 16 periods, fresh", *lead(e, x, y, K, ["set", "episode"]))
pv = read("cluster-pageviews").assign(policy=lambda d: d.title)
co, un, rp = read("cluster-combined"), read("cluster-unstable"), read("cluster-repeats")
a, b = lead(pv, "both-wait", "aware8s-wait", K), lead(co[co.trace.notna()], "both", "aware8s", K)
show("rule, page views, first 8", *a), show("rule, page views, second 8", *b), show("rule, page views, 16", *both(a, b))
show("follow, page views", lead(pv, "both-wait", "follow-wait", K)[0])
show("splits blocked, page views", lead(pv, "both-wait", "both-nosplit-wait", K)[0])
show("rule, volatility 4 (seeds 9000+)", *lead(co[co.trace.isna()], "both", "aware", K))
for q in (0.1, 1.0):
    show(f"rule, loss {q}%", *lead(un[un.loss_pct == q], "both", "aware8s", K))
for w, ref in (("pv", "aware8s"), ("v4", "aware")):
    for p in ("both", "repeat2", "repeat3"):
        show(f"rule, {w}, {p}", *lead(rp[rp.f0 == w], p, ref, K, "f1"))
d, o = read("cluster-default").assign(policy=lambda d: d.title), read("cluster-wide")
for v, ps in ((1.0, ("follow", "aware32")), (4.0, ("follow", "aware"))):
    for p in ps:
        show(f"{p}, volatility {v:g}, default", *lead(d[d.volatility == v], "adaptive-wait", p + "-wait", K))
        show(f"{p}, volatility {v:g}, off", *lead(o[o.volatility == v], "adaptive", p, K))
show("splits blocked, volatility 1, off", lead(o[o.volatility == 1.0], "adaptive", "adaptive-nosplit", K)[0])
show("rule, volatility 4, no check", *lead(d[d.volatility == 4.0], "adaptive", "aware", K))
show("retrained, rule, volatility 4 (9000+), off", *lead(read("cluster-retrained-fortification-off"), "both", "aware", K))
