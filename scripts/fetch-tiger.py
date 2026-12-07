#!/usr/bin/env python3
"""Downloads a state's TIGER/Line address ranges (ADDRFEAT) from the US Census Bureau.

  fetch-tiger.py latest-year --min 2025
      prints the newest TIGER/Line year, from --min on, that has address range files (exits 1 if
      none can be found, for example when the Census Bureau can't be reached)
  fetch-tiger.py states washington idaho --year 2025 --dir data/tiger
      writes data/tiger/<id>-addrfeat-2025.jsonl.gz for each state

ADDRFEAT is published as one zipped shapefile per county. `states` downloads every county of each
state and writes one gzipped JSON line per street segment that has a house number range. A county
the Census Bureau won't serve (its site sometimes answers "Request Rejected" for one file, again and
again) is left out with a warning, and <id>.incomplete lists such counties: the file is good to build
with but shouldn't be stored as the state's ranges for the year. Exits 1 only if nothing at all could
be downloaded:

  {"tlid": ..., "name": "N Calispel St", "lf": 1201, "lt": 1299, "rf": 1200, "rt": 1298,
   "zl": "99201", "zr": "99201", "pl": "O", "pr": "E", "coords": [[lon, lat], ...]}

l/r are the left and right sides (f from, t to); a side with no numeric range is left out. TIGER/Line
files are public domain (US Census Bureau). Coordinates are NAD83, which is within about a metre of
WGS84 in the contiguous US.
"""
import argparse
import datetime
import gzip
import json
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import shapefile

BASE = "https://www2.census.gov/geo/tiger/TIGER{year}/ADDRFEAT/"
UA = "weekly-atlas build (https://github.com/McDunkinY/weekly-atlas)"
PARALLEL = 2
# Pause after each file. The Census Bureau's site turns clients away ("Request Rejected") when they
# fetch quickly; a state it refuses is left for the next run.
PAUSE_S = 2

# State FIPS codes by ISO 3166-2 code (states/catalog.json "iso").
FIPS = {
    "AL": "01", "AK": "02", "AZ": "04", "AR": "05", "CA": "06", "CO": "08", "CT": "09", "DE": "10",
    "DC": "11", "FL": "12", "GA": "13", "HI": "15", "ID": "16", "IL": "17", "IN": "18", "IA": "19",
    "KS": "20", "KY": "21", "LA": "22", "ME": "23", "MD": "24", "MA": "25", "MI": "26", "MN": "27",
    "MS": "28", "MO": "29", "MT": "30", "NE": "31", "NV": "32", "NH": "33", "NJ": "34", "NM": "35",
    "NY": "36", "NC": "37", "ND": "38", "OH": "39", "OK": "40", "OR": "41", "PA": "42", "RI": "44",
    "SC": "45", "SD": "46", "TN": "47", "TX": "48", "UT": "49", "VT": "50", "VA": "51", "WA": "53",
    "WV": "54", "WI": "55", "WY": "56", "PR": "72",
}


def get(url, tries=6):
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=300) as resp:
                data = resp.read()
                kind = resp.headers.get("Content-Type", "?")
            if not url.endswith(".zip") or data[:2] == b"PK":
                return data
            # The Census Bureau sometimes answers with a page (busy, or turning away a client) instead
            # of the file: wait and try again.
            err = f"not a zip file ({kind}, {len(data)} bytes): {data[:200]!r}"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            err = e
        except Exception as e:  # network trouble: retry
            err = e
        print(f"{url}: try {attempt} failed: {err}", file=sys.stderr, flush=True)
        if attempt < tries:
            time.sleep(30 * attempt)
    raise RuntimeError(f"{url}: {err}")


def latest_year(minimum):
    for year in range(datetime.date.today().year, minimum - 1, -1):
        try:
            html = get(BASE.format(year=year), tries=2).decode("utf-8", "replace")
        except Exception as e:
            print(f"TIGER{year}: {e}", file=sys.stderr)
            continue
        if re.search(rf"tl_{year}_\d{{5}}_addrfeat\.zip", html):
            return year
    return None


def number(v):
    v = (v or "").strip() if isinstance(v, str) else v
    if isinstance(v, int):
        return v
    return int(v) if v and v.isdigit() else None


def county_rows(year, name):
    """(name, rows), or (name, None) if the county couldn't be downloaded."""
    try:
        data = get(BASE.format(year=year) + name, tries=4)
    except Exception as e:
        print(f"::warning::{name}: {e}", file=sys.stderr, flush=True)
        return name, None
    time.sleep(PAUSE_S)
    with tempfile.NamedTemporaryFile(suffix=".zip") as tmp:
        tmp.write(data)
        tmp.flush()
        rows = []
        with shapefile.Reader(tmp.name) as r:
            fields = [f[0] for f in r.fields[1:]]
            for rec in r.iterShapeRecords():
                a = dict(zip(fields, rec.record))
                name_ = (a.get("FULLNAME") or "").strip()
                pts = rec.shape.points
                if not name_ or len(pts) < 2:
                    continue
                row = {"tlid": a.get("TLID"), "name": name_}
                for side, s in (("l", "L"), ("r", "R")):
                    f, t = number(a.get(f"{s}FROMHN")), number(a.get(f"{s}TOHN"))
                    if f is not None and t is not None:
                        row[side + "f"], row[side + "t"] = f, t
                        row["z" + side] = (a.get(f"ZIP{s}") or "").strip() or None
                        row["p" + side] = (a.get(f"PARITY{s}") or "").strip() or None
                if "lf" not in row and "rf" not in row:
                    continue
                row["coords"] = [[round(x, 6), round(y, 6)] for x, y in pts]
                rows.append(row)
    return name, rows


def fetch_states(ids, year, out_dir):
    """Every county of each state, PARALLEL at a time, into <out_dir>/<id>-addrfeat-<year>.jsonl.gz."""
    catalog = json.loads((Path(__file__).resolve().parent.parent / "states" / "catalog.json").read_text())
    by_id = {s["id"]: s for s in catalog["states"]}
    html = get(BASE.format(year=year)).decode("utf-8", "replace")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    failed = []
    with ProcessPoolExecutor(PARALLEL) as pool:
        for sid in ids:
            fips = FIPS[by_id[sid]["iso"].split("-")[1]]
            names = sorted(set(re.findall(rf"tl_{year}_{fips}\d{{3}}_addrfeat\.zip", html)))
            if not names:
                print(f"::warning::{sid}: no TIGER{year} ADDRFEAT files for state {fips}", file=sys.stderr)
                failed.append(sid)
                continue
            out = out_dir / f"{sid}-addrfeat-{year}.jsonl.gz"
            tmp = Path(str(out) + ".part")
            total = 0
            missing = []
            with gzip.open(tmp, "wt", compresslevel=6) as f:
                for name, rows in pool.map(county_rows, [year] * len(names), names):
                    if rows is None:
                        missing.append(name)
                        continue
                    for row in rows:
                        f.write(json.dumps(row, separators=(",", ":")) + "\n")
                    total += len(rows)
            if len(missing) == len(names):
                tmp.unlink()
                failed.append(sid)
                print(f"::warning::{sid}: no county could be downloaded; left for the next run",
                      file=sys.stderr, flush=True)
                continue
            tmp.rename(out)
            marker = out_dir / f"{sid}.incomplete"
            if missing:
                # Used this run, but not stored: the next run tries the whole state again.
                marker.write_text("\n".join(missing) + "\n")
                print(f"::warning::{sid}: {len(missing)} of {len(names)} counties missing "
                      f"({', '.join(missing)}); not stored, so the next run tries again", file=sys.stderr)
            else:
                marker.unlink(missing_ok=True)
            print(f"{sid}: {len(names) - len(missing)} of {len(names)} counties, {total:,} segments with "
                  f"address ranges -> {out} ({out.stat().st_size:,} bytes)", file=sys.stderr, flush=True)
    if failed:
        print(f"not downloaded: {' '.join(failed)}", file=sys.stderr)
    return failed


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    ly = sub.add_parser("latest-year")
    ly.add_argument("--min", type=int, required=True)
    st = sub.add_parser("states")
    st.add_argument("ids", nargs="+")
    st.add_argument("--year", type=int, required=True)
    st.add_argument("--dir", required=True)
    args = p.parse_args()
    if args.cmd == "latest-year":
        y = latest_year(args.min)
        if y is None:
            sys.exit(f"no TIGER/Line ADDRFEAT year at or after {args.min} found")
        print(y)
    else:
        failed = fetch_states(args.ids, args.year, args.dir)
        # Partly done is still progress: fail only if nothing at all was downloaded.
        if failed and len(failed) == len(args.ids):
            sys.exit("no state's TIGER/Line address ranges could be downloaded")


if __name__ == "__main__":
    main()
