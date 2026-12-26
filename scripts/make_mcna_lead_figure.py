"""Figure 3 of the eight-page MCNA paper: the retrained agent minus the tuned rule, by condition.

    python scripts/make_mcna_lead_figure.py

One dot per condition, with the 95% paired interval over workloads (bootstrap; Student t for eight or 16). Prints every number.
"""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

T = {8: 2.365, 16: 2.131}
ROOT = Path(__file__).resolve().parent.parent
REC = ROOT / "results/recorded"
INK, SOFT, AGENT, RULE, LEVEL = "#191919", "#666666", "#257de0", "#f47230", "#8a8a8a"
plt.rcParams.update({"font.family": "serif", "font.serif": ["STIXGeneral"], "mathtext.fontset": "stix",
                     "font.size": 8, "pdf.fonttype": 42, "text.color": INK, "axes.labelcolor": INK,
                     "xtick.color": SOFT, "ytick.color": INK, "axes.edgecolor": "#bbbbbb"})


def lead(d: pd.DataFrame, agent: str = "both", cost: str = "cost", key: str = "seed") -> tuple:
    rule = [p for p in d.policy.unique() if p.startswith("aware")]
    assert len(rule) == 1, rule
    t = d.pivot_table(index=key, columns="policy", values=cost)
    x = (t[agent] - t[rule[0]]).dropna().to_numpy()
    if len(x) in T:      # too few for a percentile bootstrap: Student t
        half = T[len(x)] * x.std(ddof=1) / len(x) ** 0.5
        lo, hi = x.mean() - half, x.mean() + half
    else:
        m = x[np.random.default_rng(0).integers(0, len(x), (20000, len(x)))].mean(1)
        lo, hi = np.percentile(m, [2.5, 97.5])
    return x.mean(), lo, hi, int((x < 0).sum()), len(x)


w = pd.read_csv(REC / "weight-test.csv")
f = pd.read_csv(REC / "weight-fresh.csv")
w = w[w.policy.isin(["both"]) | w.policy.str.startswith("aware")]
NAMES = {"0.5": "volatility 0.5", "1": "volatility 1", "2": "volatility 2", "4": "volatility 4", "pv": "page views"}
price = [(f"$w$ = {p}, {NAMES[v]}", lead(f[(f.weight == p) & (f.policy != "both-told")], key=["set", "seed"]) if v == "pv"
          else lead(w[(w.weight == p) & (w.workload == v)]))
         for p in (0.1, 0.6, 1.0) for v in NAMES]
m = pd.read_csv(REC / "transaction-mix-fresh.csv")
mix = [(f"{int(100 * r)}% reads, {int(100 * t)}% trans.", lead(m[(m.reads == r) & (m.transactions == t)], key=["set", "seed"]))
       for r, t in ((0.99, 0.05), (0.5, 0.2), (0.8, 0.5), (0.5, 0.5))]
c = "cost_w030"
rows = lambda f: pd.read_csv(REC / f"{f}.csv")
dl, pv, co, un, rp = rows("cluster-daily"), rows("cluster-pageviews"), rows("cluster-combined"), rows("cluster-unstable"), rows("cluster-repeats")
cluster = [("page views, first 8", lead(pv[pv.title.isin(["both-wait", "aware8s-wait"])], cost=c)),
           ("page views, 8 new", lead(co[co.trace.notna()], cost=c)),
           ("page views, 16, fresh", lead(dl[dl.policy != "daily"], cost=c, key=["set", "episode"])),
           ("page views, first 8 again", lead(rp[rp.f0 == "pv"], cost=c, key="f1")),
           ("page views, 2nd training", lead(rp[rp.f0 == "pv"], "repeat2", c, "f1")),
           ("page views, 3rd training", lead(rp[rp.f0 == "pv"], "repeat3", c, "f1")),
           ("page views, 0.1% loss", lead(un[un.loss_pct == 0.1], cost=c)),
           ("page views, 1% loss", lead(un[un.loss_pct == 1.0], cost=c)),
           ("volatility 4", lead(co[co.trace.isna()], cost=c)),
           ("volatility 4, 2nd training", lead(rp[rp.f0 == "v4"], "repeat2", c, "f1")),
           ("volatility 4, 3rd training", lead(rp[rp.f0 == "v4"], "repeat3", c, "f1"))]

fig, axes = plt.subplots(1, 3, figsize=(7.1, 2.15), gridspec_kw={"width_ratios": [1, 1, 1]})
for ax, title, data in zip(axes, ("Simulator: price of movement", "Simulator: operations, page views", "CockroachDB"),
                           (price, mix, cluster)):
    print(f"\n{title}")
    for i, (name, (mean, lo, hi, won, n)) in enumerate(data):
        color = AGENT if hi < 0 else RULE if lo > 0 else LEVEL
        ax.plot([lo, hi], [i, i], color=color, lw=1.4, solid_capstyle="round")
        ax.plot(mean, i, "o" if hi < 0 else "s" if lo > 0 else "D", color=color, ms=4, mec="white", mew=0.5)
        print(f"{name:<36} {mean:+.3f} [{lo:+.3f}, {hi:+.3f}] {won}/{n}")
    ax.axvline(0, color=INK, lw=0.7)
    ax.set_yticks(range(len(data)), [n for n, _ in data], fontsize=5.9 if len(data) > 10 else 6.8)
    ax.invert_yaxis()
    ax.set_ylim(len(data) - 0.4, -0.6)
    ax.set_title(title, fontsize=8)
    ax.set_xlabel("Agent minus rule")
    ax.grid(axis="x", color="#e6e6e6", lw=0.6)
    ax.set_axisbelow(True)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.tick_params(length=2)
    ax.tick_params(axis="y", length=0)
fig.tight_layout(pad=0.3, w_pad=0.8)
out = ROOT / "paper/figures/mcna/lead.pdf"
fig.savefig(out)
print(out)
