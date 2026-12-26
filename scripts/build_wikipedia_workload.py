"""Turn the downloaded page views into recorded episodes for ``fragalloc.trace``.

    python scripts/build_wikipedia_workload.py --days DIR --hourly DIR --out results/recorded

Keyspace: pages in (project, page id) order, as separate wikis would lie in one
range-partitioned table, cut into 256 cells of equally many pages on the day before
each episode starts. A page first seen later falls into the cell its key belongs to.

``wikipedia-hours-*``: one window is an hour. A country's views on a day are spread
over its local hours by the mean daily rhythm of the Wikipedia editions read at least
98% from one country (``--hourly``: Wikimedia's hourly totals per project).
``wikipedia-days-*``: one window is a day and nothing is spread.

Countries go to the nearest of the simulator's six regions. The United States, one
country in the data, is split 76/24 between its two regions by population.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

CELLS, REGIONS = 256, 6
WINDOWS = 206                 # warm-up, 200 decisions, and the horizon's last window
US_EAST, US_WEST, EU_WEST, EU_CENTRAL, AP_SOUTHEAST, AP_NORTHEAST = range(REGIONS)
US_WEST_SHARE = 0.24          # Pacific and Mountain states' share of the population
_NEAREST = {                  # ISO 3166 codes; anything else is in Europe, Africa or West Asia
    US_EAST: "CA MX GT BZ SV HN NI CR PA CU JM HT DO PR BS BB TT LC VC GD AG DM KN AW CW SX BQ GP MQ "
             "KY TC VG VI AI MS BM MF BL CO VE EC PE BO PY UY AR CL BR GY SR GF FK PM",
    EU_WEST: "IE GB IM JE GG FR ES PT IS MA DZ GI AD FO GL EH MR SN GM GW GN SL LR CI ML CV BF GH",
    AP_SOUTHEAST: "SG MY ID TH VN PH KH LA MM BN TL IN LK BD NP BT MV PK AU NZ HK MO PG SB VU NC FJ "
                  "CX CC IO NF WF TV KI NR TO WS AS NU TK CK PF PN AF",
    AP_NORTHEAST: "JP KR KP TW CN MN GU MP PW FM MH",
}
REGION = {c: r for r, codes in _NEAREST.items() for c in codes.split()}
#: Local clock of each country by its most populous zone; the rest by region.
ZONE = {"US-E": "America/New_York", "US-W": "America/Los_Angeles", "CA": "America/Toronto",
        "MX": "America/Mexico_City", "BR": "America/Sao_Paulo", "AR": "America/Argentina/Buenos_Aires",
        "CL": "America/Santiago", "CO": "America/Bogota", "PE": "America/Lima", "EC": "America/Bogota",
        "GB": "Europe/London", "IE": "Europe/London", "PT": "Europe/London", "MA": "Africa/Casablanca",
        "FR": "Europe/Paris", "ES": "Europe/Madrid", "DZ": "Africa/Algiers", "DE": "Europe/Berlin",
        "UA": "Europe/Kyiv", "RU": "Europe/Moscow", "GR": "Europe/Athens", "FI": "Europe/Helsinki",
        "RO": "Europe/Bucharest", "BG": "Europe/Sofia", "IL": "Asia/Jerusalem", "TR": "Europe/Istanbul",
        "SA": "Asia/Riyadh", "AE": "Asia/Dubai", "IR": "Asia/Tehran", "KZ": "Asia/Almaty",
        "ZA": "Africa/Johannesburg", "KE": "Africa/Nairobi", "EG": "Africa/Cairo", "NG": "Africa/Lagos",
        "IN": "Asia/Kolkata", "LK": "Asia/Colombo", "NP": "Asia/Kathmandu", "BD": "Asia/Dhaka",
        "PK": "Asia/Karachi", "ID": "Asia/Jakarta", "TH": "Asia/Bangkok", "VN": "Asia/Ho_Chi_Minh",
        "MY": "Asia/Singapore", "SG": "Asia/Singapore", "PH": "Asia/Manila", "HK": "Asia/Hong_Kong",
        "AU": "Australia/Sydney", "NZ": "Pacific/Auckland", "JP": "Asia/Tokyo", "KR": "Asia/Seoul",
        "TW": "Asia/Taipei"}
_DEFAULT_ZONE = {US_EAST: "America/New_York", EU_WEST: "Europe/London", EU_CENTRAL: "Europe/Berlin",
                 AP_SOUTHEAST: "Asia/Singapore", AP_NORTHEAST: "Asia/Tokyo"}
#: Editions read at least 98% from one country (checked on 1 March 2024).
RHYTHM = {"ja": "Asia/Tokyo", "it": "Europe/Rome", "sv": "Europe/Stockholm", "fi": "Europe/Helsinki", "th": "Asia/Bangkok"}


def daily_rhythm(folder: Path) -> tuple[np.ndarray, list[str]]:
    """Share of a day's views in each local hour, one row for each edition present."""
    curves, used = [], []
    for name, zone in RHYTHM.items():
        path = folder / f"{name}.json"
        if not path.exists() or not path.stat().st_size:
            continue
        views = np.zeros(24)
        for item in json.loads(path.read_text())["items"]:
            at = dt.datetime.strptime(item["timestamp"], "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
            views[at.astimezone(ZoneInfo(zone)).hour] += item["views"]
        curves.append(views / views.sum())
        used.append(name)
    return np.array(curves), used


class Rhythm:
    """How a country's day is spread over its local hours, in one episode.

    shared     the mean curve for every country (the paper's workload)
    flat       no daily rhythm
    editions   each country gets one edition's own curve at random
    irregular  the mean curve, shifted by up to 3 hours, drawn anew for each country
               and day, times log-normal noise (sigma 0.3) for each hour
    """

    def __init__(self, curves: np.ndarray, kind: str, episode: int) -> None:
        self.curves, self.kind, self.mean = curves, kind, curves.mean(axis=0)
        self.rng, self.drawn = np.random.default_rng([2612, episode]), {}

    def _draw(self, key):
        if key not in self.drawn:
            if self.kind == "editions":
                self.drawn[key] = self.curves[self.rng.integers(len(self.curves))]
            else:
                noisy = np.roll(self.mean, self.rng.integers(-3, 4)) * self.rng.lognormal(0, 0.3, 24)
                self.drawn[key] = noisy / noisy.sum()
        return self.drawn[key]

    def __call__(self, code: str, day: int, hour: int) -> float:
        if self.kind == "shared":
            return self.mean[hour]
        if self.kind == "flat":
            return 1 / 24
        return self._draw(code if self.kind == "editions" else (code, day))[hour]


class Views:
    """The downloaded days, with keys that keep their order across files."""

    def __init__(self, folder: Path) -> None:
        self.folder, self.cache = folder, {}

    def day(self, day: dt.date):
        if not (self.folder / f"{day}.npz").exists():      # 8 November 2026 is empty at the source
            print(f"{day} is missing; the day before stands in for it")
            return self.day(day - dt.timedelta(1))
        if day not in self.cache:
            with np.load(self.folder / f"{day}.npz") as z:
                # "en.wikipedia" -> its first four bytes as a number: sorts as the name does.
                rank = np.array([int.from_bytes(str(p).encode()[:4].ljust(4, b"\0"), "big")
                                 for p in z["projects"]], np.int64)
                wiki = np.array([str(p).endswith(".wikipedia") for p in z["projects"]])
                keep = wiki[z["project"]] & (z["page"] < 2 ** 31)
                self.cache[day] = ((rank[z["project"]] * 2 ** 31 + z["page"])[keep],
                                   z["country"][keep], z["views"][keep].astype(float), list(z["countries"]))
            for old in [d for d in self.cache if abs((d - day).days) > 12]:
                del self.cache[old]
        return self.cache[day]


def places(code: str) -> list[tuple[int, str, float]]:
    """(region, time zone, share) of a country's views."""
    if code == "US":
        return [(US_EAST, ZONE["US-E"], 1 - US_WEST_SHARE), (US_WEST, ZONE["US-W"], US_WEST_SHARE)]
    region = REGION.get(code, EU_CENTRAL)
    return [(region, ZONE.get(code, _DEFAULT_ZONE[region]), 1.0)]


def cell_views(views: Views, day: dt.date, cuts: np.ndarray):
    """(cell, country) views on a day, and the country codes."""
    key, country, n, codes = views.day(day)
    cell = np.searchsorted(cuts, key, "right")
    return np.bincount(cell * len(codes) + country, n, CELLS * len(codes)).reshape(CELLS, -1), codes


def episode(views: Views, start: dt.date, rhythm: Rhythm | None) -> np.ndarray:
    pages = np.unique(views.day(start - dt.timedelta(1))[0])
    cuts = pages[np.arange(1, CELLS) * len(pages) // CELLS]
    out = np.zeros((WINDOWS, CELLS, REGIONS), np.float32)
    for t in range(WINDOWS):
        if rhythm is None:
            v, codes = cell_views(views, start + dt.timedelta(t), cuts)
            for j, code in enumerate(codes):
                for region, _, share in places(str(code)):
                    out[t, :, region] += share * v[:, j]
            continue
        now = dt.datetime.combine(start, dt.time(0, 30), dt.timezone.utc) + dt.timedelta(hours=t)
        if t % 24 == 0:
            v, codes = cell_views(views, now.date(), cuts)
        for j, code in enumerate(codes):
            for region, zone, share in places(str(code)):
                out[t, :, region] += share * v[:, j] * rhythm(
                    str(code), t // 24, now.astimezone(ZoneInfo(zone)).hour)
    return out / out.sum(axis=(1, 2), keepdims=True)


def spaced(first: str, last: str, n: int) -> list[dt.date]:
    a, b = dt.date.fromisoformat(first), dt.date.fromisoformat(last)
    return [a + dt.timedelta(round(k * (b - a).days / max(1, n - 1))) for k in range(n)]


SETS = {
    "hours-tune": (spaced("2024-03-02", "2024-09-18", 16), True),
    "hours-test": (spaced("2024-10-15", "2026-12-08", 32), True),
    # Retraining the agent: weeks before 6 August for training, later ones to choose with.
    "hours-train": (spaced("2024-03-02", "2024-07-28", 75), True),
    "hours-valid": (spaced("2024-08-08", "2024-09-18", 8), True),
    # The gaps between the test episodes, for any agent made after hours-test was used.
    "hours-test2": ([d + dt.timedelta(12) for d in spaced("2024-10-15", "2026-12-08", 32)[:-1]], True),
    # Before every other set, for the last training round, once all later weeks were used. The
    # source has no United States data until 19 September 2023, a gap on 25 October and in
    # 13 to 27 November, and other countries from 15 February 2024: those days are left out.
    "hours-2023": ([dt.date.fromisoformat(d) for d in (
        "2023-09-21", "2023-09-30", "2023-10-09", "2023-10-27", "2023-11-29", "2023-12-08", "2023-12-17",
        "2023-12-26", "2024-01-04", "2024-01-13", "2024-01-22", "2024-01-31")], True),
    "days-tune": ([dt.date(2024, 3, 2)], False),
    "days-test": ([dt.date(2024, 9, 25), dt.date(2025, 4, 19), dt.date(2025, 11, 11),
                   dt.date(2026, 5, 28)], False),
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=Path, required=True)
    ap.add_argument("--hourly", type=Path, required=True)
    ap.add_argument("--sets", nargs="+", default=list(SETS))
    ap.add_argument("--rhythm", choices=("shared", "flat", "editions", "irregular"), default="shared")
    ap.add_argument("--out", type=Path, default=Path("results/recorded"))
    a = ap.parse_args()
    curves, used = daily_rhythm(a.hourly)
    rhythm = curves.mean(axis=0)
    print("rhythm from", used, (24 * rhythm).round(2))
    views = Views(a.days)
    for name in a.sets:
        starts, hourly = SETS[name]
        demand = np.stack([episode(views, s, Rhythm(curves, a.rhythm, i) if hourly else None)
                           for i, s in enumerate(starts)])
        path = a.out / f"wikipedia-{name}{'' if a.rhythm == 'shared' else '-' + a.rhythm}.npz"
        np.savez_compressed(path, demand=(CELLS * demand).astype(np.float16),      # shares; replay rescales them
                           
                            starts=np.array([str(s) for s in starts]), rhythm=rhythm, editions=np.array(used))
        print(path, demand.shape, f"{path.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
