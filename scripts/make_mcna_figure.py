"""Figure 1 of the MCNA paper: cost on CockroachDB, one point per workload seed.

    python scripts/make_mcna_figure.py
"""
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
INK, SOFT = "#191919", "#666666"
STYLE = {  # policy: label, color, marker, filled
    "follow": ("Follow traffic", "#f47230", "^", True),
    "rule": ("Cost-aware rule", "#00b894", "s", True),
    "adaptive-nosplit": ("Agent, splits blocked", "#257de0", "o", False),
    "adaptive": ("Look-ahead agent", "#257de0", "o", True),
}

plt.rcParams.update({"font.family": "serif", "font.serif": ["STIXGeneral"], "mathtext.fontset": "stix",
                     "font.size": 8, "pdf.fonttype": 42, "text.color": INK, "axes.labelcolor": INK,
                     "xtick.color": SOFT, "ytick.color": SOFT, "axes.edgecolor": "#bbbbbb"})
d = pd.read_csv(ROOT / "results/recorded/cluster-wide.csv")
d["policy"] = d.policy.replace({"aware": "rule", "aware32": "rule"})
fig, axes = plt.subplots(1, 2, figsize=(3.45, 2.25), sharey=True)
handles = {}
for ax, v in zip(axes, (1.0, 4.0)):
    t = d[d.volatility == v].groupby(["seed", "policy"]).cost_w030.mean().unstack()
    x = t.index - 4999
    for p, (label, color, marker, filled) in STYLE.items():
        if p in t:
            handles[label], = ax.plot(x, t[p], ls="none", marker=marker, ms=5.5, color=color,
                                      mfc=color if filled else "white", mec="white" if filled else color,
                                      mew=0.6 if filled else 1.2, label=label)
    ax.set_title(f"Volatility {v:g}", fontsize=8, color=INK)
    ax.set_xticks(range(1, 9))
    ax.set_xlabel("Workload seed")
    ax.set_xlim(0.4, 8.6)
    ax.grid(axis="y", color="#e6e6e6", lw=0.6)
    ax.set_axisbelow(True)
    ax.spines[["top", "right"]].set_visible(False)
    ax.tick_params(length=2)
axes[0].set_ylabel("Objective cost")
fig.legend(handles.values(), handles.keys(), loc="lower center", ncol=2, frameon=False,
           handletextpad=0.2, columnspacing=1.5, fontsize=7.5)
fig.tight_layout(rect=(0, 0.13, 1, 1), pad=0.3, w_pad=0.8)
out = ROOT / "paper/figures/mcna/cluster-seeds.pdf"
fig.savefig(out)
print(out)
