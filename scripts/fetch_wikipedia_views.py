"""Download Wikimedia's daily page views by country and keep the counts.

    python scripts/fetch_wikipedia_views.py --start 2024-03-01 --end 2026-12-19 --out DIR

Source: https://analytics.wikimedia.org/published/datasets/country_project_page/
(Adeleye et al., arXiv:2308.16298): views per day, country, project and page,
with differentially private noise and small counts withheld. Each day becomes one
``DATE.npz`` with the lists ``projects`` and ``countries``, and per row ``project``
and ``country`` (indices into those lists), ``page`` and ``views``.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

URL = "https://analytics.wikimedia.org/published/datasets/country_project_page/{}.tsv"


def reduce_day(job: tuple[str, str]) -> str:
    day, out = job
    path = Path(out) / f"{day}.npz"
    if path.exists():
        return ""
    got = subprocess.run(["curl", "-sSf", "--retry", "4", URL.format(day)], capture_output=True)
    if got.returncode:
        return f"{day}: {got.stderr.decode().strip()}"
    projects, countries, rows = {}, {}, []
    for row in csv.reader(io.StringIO(got.stdout.decode("utf-8", "replace")), delimiter="\t",
                          quoting=csv.QUOTE_NONE):
        if len(row) == 7 and row[3].isdigit() and row[6].isdigit():
            rows.append((projects.setdefault(row[2], len(projects)),
                         countries.setdefault(row[1], len(countries)), int(row[3]), int(row[6])))
    if not rows:
        return f"{day}: no usable rows"
    x = np.array(rows, np.int64)
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, projects=np.array(list(projects)), countries=np.array(list(countries)),
                        project=x[:, 0].astype(np.int16), country=x[:, 1].astype(np.int16),
                        page=x[:, 2], views=x[:, 3].astype(np.int32))
    tmp.rename(path)
    return ""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", type=dt.date.fromisoformat, required=True)
    ap.add_argument("--end", type=dt.date.fromisoformat, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    days = [str(a.start + dt.timedelta(k)) for k in range((a.end - a.start).days + 1)]
    with ProcessPoolExecutor(a.workers) as pool:
        problems = [p for p in pool.map(reduce_day, [(d, str(a.out)) for d in days]) if p]
    print(f"{len(days) - len(problems)} of {len(days)} days in {a.out}")
    print("\n".join(problems))


if __name__ == "__main__":
    main()
