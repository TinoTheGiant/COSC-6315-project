"""Demand for the next few windows, continued from the last few.

An action serves the window *after* the one it was chosen on, and under fast
drift demand has turned by then. This continues each key range's recent trend,
region by region. It reads counts only: nothing here knows how the simulator's
workload is generated.

A surge that lifts a whole region is not a trend. It appears as a common factor
over all key ranges, so the median change of each region is taken out and the
surge is held where it is. A surge that has not started cannot be foreseen.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from fragalloc.workload import WorkloadWindow

#: Windows back from which the trend is measured, and the share of it that
#: survives each further window. Chosen by forecast error on workload seeds
#: 20000-20005; 1 or 2 back and 0.85 to 0.95 are within 2% of each other.
TREND_LAG, TREND_KEEP = 2, 0.95


def _trend(now: np.ndarray, before: np.ndarray, lag: int) -> np.ndarray:
    """Log change per window of each row and region, less the region's median."""
    floor = 1e-3 * now.sum() / now.size
    d = np.log((now + floor) / (before + floor)) / lag
    return d - np.median(d, axis=0)


def forecast(now: WorkloadWindow, before: WorkloadWindow, steps: int,
             keep: float = TREND_KEEP) -> list[WorkloadWindow]:
    """The ``steps`` windows after ``now``. ``before`` is an earlier window."""
    lag = max(1, now.index - before.index)
    single = now.reads + now.writes
    d = _trend(single, before.reads + before.writes, lag)
    d_txn = _trend(now.txn_counts, before.txn_counts, lag)
    out, reach = [], 0.0
    for h in range(1, steps + 1):
        reach += keep ** h
        grow, grow_txn = (np.exp(np.clip(x * reach, -4, 4)) for x in (d, d_txn))
        scale = single.sum() / (single * grow).sum()
        scale_txn = now.txn_counts.sum() / (now.txn_counts * grow_txn).sum()
        out.append(replace(now, index=now.index + h, reads=now.reads * grow * scale,
                           writes=now.writes * grow * scale,
                           txn_counts=now.txn_counts * grow_txn * scale_txn))
    return out
