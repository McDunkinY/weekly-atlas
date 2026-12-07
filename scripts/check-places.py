#!/usr/bin/env python3
"""Checks a state's offline search file, and shows how to search one.

  check-places.py <file.sqlite> --state washington [--checks states/places-checks.json]
                  [--bytes N --previous-bytes N] [--report checks.json]
  check-places.py <file.sqlite> --query "1200 N Calispel St, Spokane"

search() below is a plain reference for apps: full-text match first, then a house number placed
along a TIGER/Line address range when no address point has it.

Weekly checks (all must pass for the file to be published):
- sampled OpenStreetMap addresses are found at their own point;
- sampled TIGER address ranges place a house number on the range's segment;
- sampled businesses and places of interest are found by name and city;
- the state's own checks in states/places-checks.json (a known interpolated address, a known place);
- the download is no more than 30% smaller than last week's.
"""
import argparse
import json
import math
import random
import sqlite3
import sys

from places_common import CODE_TABLES, COORD_SCALE, decode_line, tokens


def metres(lon1, lat1, lon2, lat2):
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    y = math.radians(lat2 - lat1)
    return 6371000 * math.hypot(x, y)


def fts(db, words, table=None, limit=500):
    if not words:
        return []
    match = " ".join(f'"{w}"' for w in words)
    sql = "SELECT docid FROM search WHERE search MATCH ?"
    params = [match]
    if table:
        sql += " AND docid % 8 = ?"
        params.append({v: k for k, v in CODE_TABLES.items()}[table])
    sql += " LIMIT ?"
    params.append(limit)
    return [(CODE_TABLES[d % 8], d // 8) for (d,) in db.execute(sql, params)]


def row(db, table, rowid):
    cur = db.execute(f"SELECT * FROM {table} WHERE id = ?", (rowid,))
    names = [c[0] for c in cur.description]
    r = dict(zip(names, cur.fetchone()))
    r["table"] = table
    r["lat"] = r["lat"] / COORD_SCALE
    r["lon"] = r["lon"] / COORD_SCALE
    return r


def distance_to_line(lon, lat, coords):
    """Metres from a point to a line (not just to its vertices: a rural segment can run a mile
    between two points)."""
    k = math.cos(math.radians(lat))
    best = float("inf")
    for (x1, y1), (x2, y2) in zip(coords, coords[1:] or coords):
        ax, ay = (x1 - lon) * k, y1 - lat
        bx, by = (x2 - lon) * k, y2 - lat
        dx, dy = bx - ax, by - ay
        L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0, min(1, -(ax * dx + ay * dy) / L))
        px, py = ax + t * dx, ay + t * dy
        best = min(best, math.radians(math.hypot(px, py)) * 6371000)
    return best


def point_along(coords, t):
    """The point a fraction t (0-1) of the way along a line."""
    lengths = [metres(*a, *b) for a, b in zip(coords, coords[1:])]
    total = sum(lengths)
    if total == 0:
        return coords[0]
    goal = t * total
    for (a, b), l in zip(zip(coords, coords[1:]), lengths):
        if goal <= l and l > 0:
            f = goal / l
            return a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
        goal -= l
    return coords[-1]


STREET_PIECES = 5000  # street rows a house number search looks at
GAP_NUMBERS = 200  # how far past the known ranges a number may be placed (about two blocks)


def end_points(a, b, geom):
    """((lowest number, its point), (highest number, its point)) of a range."""
    coords = decode_line(geom)
    first, last = coords[0], coords[-1]
    return ((a, first), (b, last)) if a <= b else ((b, last), (a, first))


def fits(parity, number):
    return not (parity == "odd" and number % 2 == 0 or parity == "even" and number % 2 == 1)


def interpolate(db, number, words):
    """House number `number` on the streets matching `words`, placed along their address ranges.

    A number in no range (TIGER leaves out some blocks, or numbers past the end of a street) is placed
    between the nearest ranges below and above it on the same street, or at the end of the nearest
    one, if that is no more than GAP_NUMBERS away. Those results have "approximate": True."""
    out, near = [], []
    # Every matching street piece, not just the first few: on a rural grid one road name repeats in
    # dozens of 5 km pieces across the state, and the number is on only one of them.
    for _, sid in fts(db, words, table="street", limit=STREET_PIECES):
        name, city = db.execute("SELECT name, city FROM street WHERE id = ?", (sid,)).fetchone()
        below = above = None
        for postcode, a, b, side, parity, geom in db.execute(
                "SELECT postcode, from_number, to_number, side, parity, geom FROM range WHERE street_id = ?",
                (sid,)):
            if not fits(parity, number):
                continue
            row = {"table": "range", "number": str(number), "street": name, "city": city,
                   "postcode": postcode, "side": side}
            if min(a, b) <= number <= max(a, b):
                t = 0.5 if a == b else (number - a) / (b - a)
                row["lon"], row["lat"] = point_along(decode_line(geom), t)
                out.append(row)
                continue
            (lo, lo_pt), (hi, hi_pt) = end_points(a, b, geom)
            if hi < number and (below is None or hi > below[0]):
                below = (hi, hi_pt, row)
            if lo > number and (above is None or lo < above[0]):
                above = (lo, lo_pt, row)
        if out:
            continue
        if below and above and above[0] - below[0] <= GAP_NUMBERS:
            t = (number - below[0]) / (above[0] - below[0])
            (x0, y0), (x1, y1) = below[1], above[1]
            row = dict(below[2], lon=x0 + (x1 - x0) * t, lat=y0 + (y1 - y0) * t, approximate=True)
            near.append((0, row))
        else:
            for end in (below, above):
                if end and abs(end[0] - number) <= GAP_NUMBERS:
                    near.append((abs(end[0] - number), dict(end[2], lon=end[1][0], lat=end[1][1],
                                                           approximate=True)))
    return out or [r for _, r in sorted(near, key=lambda x: x[0])]


def search(db, query, limit=20):
    """Rows matching every word of the query, best first. A query that starts with a house number
    that no address point has gives points placed along the street's address ranges instead."""
    words = tokens(query)
    found = [row(db, t, i) for t, i in fts(db, words)]
    number = words[0] if words and words[0].isdigit() else None
    if number and not any(r["table"] == "addr" and r["number"].lower() == number for r in found):
        found = interpolate(db, int(number), words[1:]) + found
    rank = {"addr": 0, "range": 1, "poi": 2, "place": 3, "street": 4}
    found.sort(key=lambda r: (rank[r["table"]], -(r.get("population") or 0)))
    return found[:limit]


def explain(db, query):
    """What the file has for a query that found nothing: the streets its words match (without a
    leading house number) and their address ranges."""
    words = tokens(query)
    if words and words[0].isdigit():
        words = words[1:]
    for _, sid in fts(db, words, table="street", limit=10):
        name, city, lat, lon = db.execute("SELECT name, city, lat, lon FROM street WHERE id = ?", (sid,)).fetchone()
        print(f"     street: {name}, {city} at {lat / COORD_SCALE:.5f},{lon / COORD_SCALE:.5f}")
        for a, b, side, parity, geom in db.execute(
                "SELECT from_number, to_number, side, parity, geom FROM range WHERE street_id = ? "
                "ORDER BY min(from_number, to_number) LIMIT 40", (sid,)):
            x, y = decode_line(geom)[0]
            print(f"       range {a}-{b} {side} {parity} at {y:.5f},{x:.5f}")
    for street, city, a, b in db.execute(
            "SELECT s.name, s.city, r.from_number, r.to_number FROM range r JOIN street s ON s.id = r.street_id "
            "WHERE s.name LIKE ? LIMIT 20", (f"%{max(words, key=len)}%",)):
        print(f"     range on {street}, {city}: {a}-{b}")


def label(r):
    if r["table"] in ("addr", "range"):
        approx = " (approximate)" if r.get("approximate") else ""
        return f"{r['number']} {r['street']}, {r.get('city') or '?'}{approx}"
    return f"{r['name']}, {r.get('city') or r.get('county') or '?'}"


def run_checks(db, args):
    rnd = random.Random(args.state)
    checks, failures = [], []

    def record(name, ok, detail):
        checks.append({"check": name, "ok": ok, "detail": detail})
        print(f"{'ok  ' if ok else 'FAIL'} {name}: {detail}")
        if not ok:
            failures.append(f"{name}: {detail}")

    counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("addr", "poi", "place", "street", "range")}
    meta = dict(db.execute("SELECT key, value FROM meta"))
    record("rows", all(counts[t] > 0 for t in ("addr", "poi", "place", "street")),
           ", ".join(f"{t} {n:,}" for t, n in counts.items()))
    record("TIGER address ranges", counts["range"] > 0,
           f"{counts['range']:,} ranges (TIGER/Line {meta.get('tiger_year') or 'missing'})")

    def sample(sql, n):
        ids = [r[0] for r in db.execute(sql)]
        return rnd.sample(ids, min(n, len(ids)))

    # OpenStreetMap address points find their own point.
    ids = sample("SELECT id FROM addr WHERE city IS NOT NULL", 50)
    hit = 0
    for i in ids:
        a = row(db, "addr", i)
        q = f"{a['number']} {a['street']} {a['city']}"
        if any(r["table"] == "addr" and r["id"] == i for r in search(db, q, limit=500)):
            hit += 1
        else:
            print(f"     not found: {q}")
    record("OSM addresses", ids and hit >= 0.9 * len(ids), f"{hit} of {len(ids)} sampled addresses found")

    # Address ranges place a number on their segment.
    ids = sample("SELECT id FROM range WHERE from_number <> to_number", 30)
    hit = 0
    for i in ids:
        street, city, a, b, parity, geom = db.execute(
            "SELECT s.name, s.city, r.from_number, r.to_number, r.parity, r.geom FROM range r "
            "JOIN street s ON s.id = r.street_id WHERE r.id = ?", (i,)).fetchone()
        n = (a + b) // 2
        if parity == "odd" and n % 2 == 0 or parity == "even" and n % 2 == 1:
            n += 1 if n < max(a, b) else -1
        coords = decode_line(geom)
        q = f"{n} {street} {city or ''}"
        found = search(db, q, limit=500)
        if any(distance_to_line(r["lon"], r["lat"], coords) < 150 for r in found):
            hit += 1
        else:
            print(f"     not placed: {q}")
    record("interpolated addresses", not ids or hit >= 0.8 * len(ids),
           f"{hit} of {len(ids)} sampled ranges place their number" if ids else "no ranges to sample")

    # Businesses and places of interest by name.
    ids = sample("SELECT id FROM poi WHERE city IS NOT NULL", 50)
    hit = 0
    for i in ids:
        p = row(db, "poi", i)
        q = f"{p['name']} {p['city']}"
        if any(r["table"] == "poi" and r["id"] == i for r in search(db, q, limit=500)):
            hit += 1
        else:
            print(f"     not found: {q}")
    record("places of interest", ids and hit >= 0.9 * len(ids), f"{hit} of {len(ids)} sampled found by name")

    # The state's own known searches.
    for c in args.state_checks:
        # As an app does near the car: of the matches, the one nearest the expected point.
        want = c.get("table")
        found = [r for r in search(db, c["query"], limit=500) if not want or r["table"] in want]
        if not found:
            record(f"\"{c['query']}\"", False, "nothing found")
            explain(db, c["query"])
            continue
        best = min(found, key=lambda r: metres(r["lon"], r["lat"], *c["near"]))
        d = metres(best["lon"], best["lat"], *c["near"])
        record(f"\"{c['query']}\"", d <= c["within_m"],
               f"{label(best)} ({best['table']}) at {best['lon']:.6f},{best['lat']:.6f}, {d:.0f} m from the "
               f"expected point (allowed {c['within_m']} m)")

    if args.previous_bytes:
        record("size", args.bytes >= args.previous_bytes * 0.7,
               f"{args.bytes:,} bytes, last week {args.previous_bytes:,}")
    return checks, failures


def main():
    p = argparse.ArgumentParser()
    p.add_argument("db")
    p.add_argument("--state")
    p.add_argument("--checks")
    p.add_argument("--bytes", type=int, default=0)
    p.add_argument("--previous-bytes", type=int, default=0)
    p.add_argument("--report")
    p.add_argument("--query")
    args = p.parse_args()
    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    if args.query:
        for r in search(db, args.query):
            print(f"{r['table']:6} {label(r):60} {r['lat']:.6f},{r['lon']:.6f}")
        return
    args.state_checks = []
    if args.checks:
        args.state_checks = json.load(open(args.checks)).get(args.state, [])
    checks, failures = run_checks(db, args)
    if args.report:
        with open(args.report, "w") as f:
            json.dump({"checks": checks, "failures": failures}, f, indent=2, ensure_ascii=False)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
