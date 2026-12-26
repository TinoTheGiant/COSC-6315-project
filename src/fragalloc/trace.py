"""Demand replayed from recorded page views instead of drawn from the drift model.

A trace file (``scripts/build_wikipedia_workload.py``) holds ``demand``,
``(episode, window, cell, region)``: how much of the traffic each cell received from
each region. The workload seed picks the episode. The recording has no writes and
no transactions, so those follow the same rules as the synthetic workload: the same
read share, and fixed templates of nearby cells, whose requests come from where
their cells' requests come from.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np

from fragalloc.config import WorkloadConfig
from fragalloc.topology import Topology
from fragalloc.workload import WorkloadGenerator, WorkloadWindow


@lru_cache(maxsize=4)
def _demand(path: str) -> np.ndarray:
    with np.load(path) as z:
        return z["demand"]


class TraceGenerator(WorkloadGenerator):
    """The generator's interface over one recorded episode."""

    def __init__(self, cfg: WorkloadConfig, topology: Topology, rng: np.random.Generator,
                 horizon: int, episode: int) -> None:
        demand = _demand(str(Path(cfg.trace)))
        if not 0 <= episode < len(demand):
            raise IndexError(f"{cfg.trace} has episodes 0 to {len(demand) - 1}, not {episode}")
        d = demand[episode].astype(np.float64)
        if d.shape[0] <= horizon or d.shape[1:] != (cfg.n_cells, topology.n_regions):
            raise ValueError(f"trace shape {d.shape} does not fit horizon {horizon}")
        self.cfg, self.topology, self.horizon, self._rng = cfg, topology, int(horizon), rng
        self._d = d / d.sum(axis=(1, 2), keepdims=True)
        self.cell_popularity = self._d.mean(axis=0).sum(axis=1)
        self.cell_popularity /= self.cell_popularity.sum()
        if cfg.txn_seed:
            rng = np.random.default_rng([cfg.txn_seed, episode])
        self.template_cells, self.template_is_write = self._draw_templates(rng)

    def window(self, t: int) -> WorkloadWindow:
        if not 0 <= t <= self.horizon:
            raise IndexError(f"window {t} outside horizon [0, {self.horizon}]")
        cfg, d = self.cfg, self._d[t]
        txn = d[self.template_cells].sum(axis=1)
        single = cfg.ops_per_window * (1.0 - cfg.txn_fraction) * d
        return WorkloadWindow(index=t, reads=single * cfg.read_fraction,
                              writes=single * (1.0 - cfg.read_fraction),
                              txn_counts=txn / txn.sum() * cfg.ops_per_window * cfg.txn_fraction,
                              centroid_angle=0.0, spike_multiplier=np.ones(self.topology.n_regions))


def build_generator(cfg: WorkloadConfig, topology: Topology, rng: np.random.Generator,
                    horizon: int, seed: int) -> WorkloadGenerator:
    """The recorded workload if the configuration names one, else the synthetic one."""
    if cfg.trace:
        return TraceGenerator(cfg, topology, rng, horizon, seed)
    return WorkloadGenerator(cfg, topology, rng, horizon)
