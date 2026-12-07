#!/usr/bin/env python3
"""Builds one state's offline search file (SQLite with an FTS4 index).

  build-places.py --pbf search.osm.pbf --boundaries boundaries.osm.pbf --relations relations.osm.pbf
                  --area area.poly --out washington-places.sqlite
                  [--tiger washington.addrfeat.jsonl.gz ...] --state washington --osm-date ... ...

Inputs (made by build-places.sh from the state's extract merged with its neighbours' and cut to the
state plus the buffer):
  --pbf         objects that can be searched for: addresses, named places, businesses, streets
  --boundaries  administrative boundary relations (counties and cities) with their ways and nodes
  --relations   named or addressed multipolygon relations (parks, campuses, large buildings)
  --tiger       TIGER/Line address ranges from fetch-tiger.py (state and neighbours)
  --area        the state plus the buffer, as an Osmium .poly file

The tables and how to read them are described in the README ("Offline search") and in
places_common.py. Prints a JSON summary of row counts.
"""
import argparse
import gzip
import json
import math
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import osmium
import shapely
from shapely import wkb
from shapely.geometry import LineString, Point, Polygon

from places_common import (CELL_COLUMNS, CELL_DEGREES, COORD_SCALE, TABLE_CODES, cell, encode_line,
                           name_key, search_text, to_int)

SCHEMA_SQL = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;
CREATE TABLE county (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE addr (
  id INTEGER PRIMARY KEY, number TEXT NOT NULL, street TEXT NOT NULL, unit TEXT, city TEXT, county INTEGER,
  postcode TEXT, lat INTEGER NOT NULL, lon INTEGER NOT NULL, cell INTEGER NOT NULL);
CREATE TABLE poi (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, number TEXT, street TEXT, city TEXT,
  county INTEGER, lat INTEGER NOT NULL, lon INTEGER NOT NULL, cell INTEGER NOT NULL);
CREATE TABLE place (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, population INTEGER, county INTEGER,
  lat INTEGER NOT NULL, lon INTEGER NOT NULL, cell INTEGER NOT NULL);
CREATE TABLE street (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, city TEXT, county INTEGER,
  min_lat INTEGER NOT NULL, min_lon INTEGER NOT NULL, max_lat INTEGER NOT NULL, max_lon INTEGER NOT NULL,
  lat INTEGER NOT NULL, lon INTEGER NOT NULL, cell INTEGER NOT NULL);
CREATE TABLE range (
  id INTEGER PRIMARY KEY, street_id INTEGER NOT NULL, postcode TEXT,
  from_number INTEGER NOT NULL, to_number INTEGER NOT NULL, side TEXT NOT NULL, parity TEXT NOT NULL,
  geom BLOB NOT NULL);
CREATE VIRTUAL TABLE search USING fts4(text, content="", matchinfo=fts3, tokenize=unicode61);
"""
INDEX_SQL = """
CREATE INDEX addr_cell ON addr (cell);
CREATE INDEX poi_cell ON poi (cell);
CREATE INDEX place_cell ON place (cell);
CREATE INDEX street_cell ON street (cell);
CREATE INDEX range_street ON range (street_id);
"""

POI_KEYS = ["amenity", "shop", "tourism", "leisure", "office", "craft", "healthcare", "historic"]
POI_VALUES = {
    "aeroway": {"aerodrome", "terminal", "heliport"},
    "railway": {"station", "halt"},
    "public_transport": {"station"},
    "natural": {"peak", "volcano", "beach", "bay", "cape", "spring", "glacier", "saddle", "arch",
                "cave_entrance", "hot_spring"},
    "waterway": {"waterfall", "dam"},
    "man_made": {"lighthouse", "pier", "observation_tower"},
    "boundary": {"national_park", "protected_area"},
    "landuse": {"cemetery", "recreation_ground"},
    "building": {"stadium", "hospital", "school", "university", "church", "train_station"},
}
SKIP_VALUES = {"yes", "no", "vacant", "disused"}
PLACE_KINDS = {"city", "town", "village", "hamlet", "borough", "suburb", "quarter", "neighbourhood",
               "locality", "island", "islet", "square", "isolated_dwelling"}
# Towns and villages a point with no city boundary is named after, nearest first, up to this far.
PLACE_FALLBACK = {"city", "town", "village", "hamlet"}
PLACE_FALLBACK_DEG = 0.08  # about 6-9 km
SKIP_HIGHWAY = {"bus_stop", "platform", "proposed", "construction", "abandoned", "razed", "elevator",
                "corridor", "emergency_access_point", "street_lamp", "traffic_signals", "crossing"}
STREET_GROUP_DEG = (0.065, 0.045)  # about 5 km at US latitudes (lon, lat)
TIGER_MATCH_DEG = 0.004  # a TIGER segment takes the name of an OSM street this close (about 300-450 m)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def read_poly(path):
    """Osmium .poly -> shapely (multi)polygon."""
    polys, ring, outer, holes = [], None, None, []
    lines = [l.strip() for l in Path(path).read_text().splitlines()]
    i = 1
    while i < len(lines):
        l = lines[i]
        if l == "END":
            break
        name = l
        coords = []
        i += 1
        while lines[i] != "END":
            x, y = lines[i].split()[:2]
            coords.append((float(x), float(y)))
            i += 1
        if name.startswith("!"):
            holes.append(coords)
        else:
            polys.append([coords, []])
        if name.startswith("!") and polys:
            polys[-1][1].append(holes.pop())
        i += 1
    return shapely.make_valid(shapely.MultiPolygon([Polygon(o, h) for o, h in polys]))


def kind_of(tags):
    for k in POI_KEYS:
        v = tags.get(k)
        if v and v not in SKIP_VALUES:
            return f"{k}={v}"
    for k, values in POI_VALUES.items():
        v = tags.get(k)
        if v in values:
            return f"{k}={v}"
    return None


def first_number(text):
    try:
        return int(text.replace(",", "").split()[0])
    except (ValueError, IndexError, AttributeError):
        return None


class Rows:
    """Points with their attributes, collected before cities and counties are filled in."""

    def __init__(self):
        self.addr, self.poi, self.place = [], [], []
        self.ways = []  # named highways: (name, mid lon, mid lat, minlon, minlat, maxlon, maxlat)


def add_object(rows, tags, lon, lat):
    """An address, business or place at lon, lat (a node, or a way's or area's centre)."""
    number = tags.get("addr:housenumber")
    street = tags.get("addr:street") or tags.get("addr:place")
    name = tags.get("name")
    kind = kind_of(tags) if name else None
    if kind:
        rows.poi.append((name, kind, number, street, tags.get("addr:city"), lon, lat))
    if number and street and not kind:
        for n in number.replace(",", ";").split(";"):
            n = n.strip()
            if n:
                rows.addr.append((n, street, tags.get("addr:unit"), tags.get("addr:city"),
                                  tags.get("addr:postcode"), lon, lat))
    if name and tags.get("place") in PLACE_KINDS:
        rows.place.append((name, tags["place"], first_number(tags.get("population")), lon, lat))


def centre(coords):
    """A way's centre: the polygon centroid for a closed way (if inside), else its middle point."""
    if len(coords) >= 4 and coords[0] == coords[-1]:
        poly = Polygon(coords)
        if poly.is_valid and poly.area > 0:
            c = poly.centroid
            if poly.contains(c):
                return c.x, c.y
            p = poly.representative_point()
            return p.x, p.y
    x, y = coords[len(coords) // 2]
    return x, y


def read_osm(args):
    rows = Rows()
    log("reading searchable objects")
    for o in osmium.FileProcessor(args.pbf).with_locations():
        tags = o.tags
        if o.is_node():
            if len(tags):
                loc = o.location
                if loc.valid():
                    add_object(rows, tags, loc.lon, loc.lat)
        elif o.is_way():
            try:
                coords = [(n.lon, n.lat) for n in o.nodes]
            except osmium.InvalidLocationError:
                coords = [(n.lon, n.lat) for n in o.nodes if n.location.valid()]
            if len(coords) < 2:
                continue
            hw = tags.get("highway")
            name = tags.get("name")
            if hw and name and hw not in SKIP_HIGHWAY:
                xs, ys = [c[0] for c in coords], [c[1] for c in coords]
                mx, my = coords[len(coords) // 2]
                rows.ways.append((name, mx, my, min(xs), min(ys), max(xs), max(ys)))
                for alt in ("alt_name", "official_name", "old_name"):
                    if tags.get(alt):
                        rows.ways.append((tags[alt], mx, my, min(xs), min(ys), max(xs), max(ys)))
                if not (tags.get("addr:housenumber") or kind_of(tags)):
                    continue
            if "addr:housenumber" in tags or "name" in tags:
                add_object(rows, tags, *centre(coords))
    log("reading named and addressed multipolygons")
    for o in osmium.FileProcessor(args.relations).with_areas():
        if o.is_area() and not o.from_way():
            tags = o.tags
            if not ("addr:housenumber" in tags or "name" in tags):
                continue
            try:
                geom = wkb.loads(osmium.geom.WKBFactory().create_multipolygon(o), hex=True)
            except Exception:
                continue
            if geom.is_empty:
                continue
            p = geom.centroid if geom.contains(geom.centroid) else geom.representative_point()
            add_object(rows, tags, p.x, p.y)
    log(f"{len(rows.addr):,} addresses, {len(rows.poi):,} businesses and places of interest, "
        f"{len(rows.place):,} towns and neighbourhoods, {len(rows.ways):,} named street ways")
    return rows


def read_boundaries(path):
    """Counties (admin_level 6) and cities (7 and 8) as shapely geometries."""
    out = {6: [], 7: [], 8: []}
    factory = osmium.geom.WKBFactory()
    for o in osmium.FileProcessor(path).with_areas():
        if not o.is_area() or o.from_way():
            continue
        tags = o.tags
        if tags.get("boundary") != "administrative" or not tags.get("name"):
            continue
        try:
            level = int(tags.get("admin_level", ""))
        except ValueError:
            continue
        if level not in out:
            continue
        try:
            geom = wkb.loads(factory.create_multipolygon(o), hex=True)
        except Exception:
            continue
        if not geom.is_empty:
            out[level].append((tags["name"], geom))
    log("boundaries: " + ", ".join(f"level {k}: {len(v)}" for k, v in out.items()))
    return out


def label_points(lons, lats, regions):
    """For each point, the name of the region containing it (None if none). regions: [(name, geom)],
    later ones win where they overlap."""
    labels = np.full(len(lons), None, dtype=object)
    for name, geom in regions:
        minx, miny, maxx, maxy = geom.bounds
        idx = np.nonzero((lons >= minx) & (lons <= maxx) & (lats >= miny) & (lats <= maxy))[0]
        if len(idx) == 0:
            continue
        shapely.prepare(geom)
        inside = shapely.contains_xy(geom, lons[idx], lats[idx])
        labels[idx[inside]] = name
    return labels


class Labeller:
    def __init__(self, boundaries, places):
        self.counties = boundaries[6]
        # Level 8 (cities in most states) wins over level 7 where both exist.
        self.cities = boundaries[7] + boundaries[8]
        towns = [(n, lon, lat) for n, k, _, lon, lat in places if k in PLACE_FALLBACK]
        self.town_names = [t[0] for t in towns]
        self.town_tree = shapely.STRtree(shapely.points([(t[1], t[2]) for t in towns])) if towns else None

    def label(self, lons, lats, given_city=None):
        lons = np.asarray(lons, dtype=float)
        lats = np.asarray(lats, dtype=float)
        county = label_points(lons, lats, self.counties)
        city = label_points(lons, lats, self.cities)
        if given_city is not None:
            for i, c in enumerate(given_city):
                if c:
                    city[i] = c
        missing = np.nonzero(city == None)[0]  # noqa: E711 (numpy object array)
        if len(missing) and self.town_tree is not None:
            pts = shapely.points(np.column_stack([lons[missing], lats[missing]]))
            hits = self.town_tree.query_nearest(pts, max_distance=PLACE_FALLBACK_DEG, all_matches=False)
            for i_pt, i_town in zip(*hits):
                city[missing[i_pt]] = self.town_names[i_town]
        return city, county


class Counties:
    """County names to the small numbers stored in each row (the county table)."""

    def __init__(self):
        self.ids = {}

    def __call__(self, names):
        return [None if n is None else self.ids.setdefault(n, len(self.ids) + 1) for n in names]


def read_tiger(paths, area):
    """TIGER/Line address ranges inside the area: one entry per numbered side of a segment."""
    shapely.prepare(area)
    out = []
    seen = set()
    for path in paths:
        with gzip.open(path, "rt") as f:
            for line in f:
                r = json.loads(line)
                # A segment on a county line can be in both counties' files.
                key = (r["tlid"], r.get("lf"), r.get("lt"), r.get("rf"), r.get("rt"))
                if key in seen:
                    continue
                coords = r["coords"]
                mid = coords[len(coords) // 2]
                if not shapely.contains_xy(area, mid[0], mid[1]):
                    continue
                seen.add(key)
                out.append(r)
    log(f"TIGER: {len(out):,} segments with address ranges in the area")
    return out


def parity_name(p, a, b):
    if p in ("O", "E", "B"):
        return {"O": "odd", "E": "even", "B": "both"}[p]
    if a % 2 == b % 2:
        return "odd" if a % 2 else "even"
    return "both"


def build(args):
    area = read_poly(args.area)
    rows = read_osm(args)
    boundaries = read_boundaries(args.boundaries)
    labeller = Labeller(boundaries, rows.place)
    tiger = read_tiger(args.tiger, area) if args.tiger else []

    # Only what's inside the area (the extract cut keeps whole multipolygons, which can reach past it).
    shapely.prepare(area)

    def inside(items, lon_i, lat_i):
        if not items:
            return items
        lons = np.array([r[lon_i] for r in items])
        lats = np.array([r[lat_i] for r in items])
        keep = shapely.contains_xy(area, lons, lats)
        return [r for r, k in zip(items, keep) if k]

    rows.addr = inside(rows.addr, 5, 6)
    rows.poi = inside(rows.poi, 5, 6)
    rows.place = inside(rows.place, 3, 4)
    rows.ways = inside(rows.ways, 1, 2)

    db_path = Path(args.out)
    db_path.unlink(missing_ok=True)
    db = sqlite3.connect(db_path)
    db.executescript("PRAGMA page_size = 4096; PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;")
    db.executescript(SCHEMA_SQL)
    docs = []
    county_id = Counties()

    def doc(table, rowid, *text):
        docs.append((rowid * 8 + TABLE_CODES[table], search_text(*text)))

    log("addresses: cities and counties")
    a = rows.addr
    city, county = labeller.label([r[5] for r in a], [r[6] for r in a], [r[3] for r in a])
    county = county_id(county)
    # Sorted by street, then number, so nearby rows share pages (smaller file, faster lookups).
    order = sorted(range(len(a)), key=lambda i: (a[i][1], city[i] or "", a[i][0]))
    batch = []
    for rowid, i in enumerate(order, 1):
        number, street, unit, _, postcode, lon, lat = a[i]
        batch.append((rowid, number, street, unit, city[i], county[i], postcode, to_int(lat), to_int(lon),
                      cell(lat, lon)))
        doc("addr", rowid, number, street, unit, city[i], postcode)
    db.executemany("INSERT INTO addr VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
    counts = {"addr": len(batch)}

    log("businesses and places of interest")
    p = rows.poi
    city, county = labeller.label([r[5] for r in p], [r[6] for r in p], [r[4] for r in p])
    county = county_id(county)
    batch = []
    for rowid, (r, c, co) in enumerate(zip(p, city, county), 1):
        name, kind, number, street, _, lon, lat = r
        batch.append((rowid, name, kind, number, street, c, co, to_int(lat), to_int(lon), cell(lat, lon)))
        doc("poi", rowid, name, kind.split("=", 1)[1].replace("_", " "), number, street, c)
    db.executemany("INSERT INTO poi VALUES (?,?,?,?,?,?,?,?,?,?)", batch)
    counts["poi"] = len(batch)

    log("towns and neighbourhoods")
    pl = rows.place
    _, county_names = labeller.label([r[3] for r in pl], [r[4] for r in pl])
    county = county_id(county_names)
    batch = []
    for rowid, (r, co) in enumerate(zip(pl, county), 1):
        name, kind, population, lon, lat = r
        batch.append((rowid, name, kind, population, co, to_int(lat), to_int(lon), cell(lat, lon)))
        doc("place", rowid, name, county_names[rowid - 1])
    db.executemany("INSERT INTO place VALUES (?,?,?,?,?,?,?,?)", batch)
    counts["place"] = len(batch)

    log("streets")
    w = rows.ways
    city, county = labeller.label([r[1] for r in w], [r[2] for r in w])
    county = county_id(county)
    streets = group_streets([(r[0], r[1], r[2], r[3], r[4], r[5], r[6], c, co) for r, c, co in zip(w, city, county)])

    log("TIGER address ranges")
    range_count, extra_streets, matched = tiger_ranges(tiger, streets, labeller, county_id)
    streets += extra_streets
    batch = []
    ranges = []
    county_name = {v: k for k, v in county_id.ids.items()}
    for rowid, s in enumerate(sorted(streets, key=lambda s: (s["name"], s["city"] or "", s["lat"])), 1):
        for postcode, a, b, side, parity, geom in sorted(s["ranges"], key=lambda r: (min(r[1], r[2]), r[3])):
            ranges.append((rowid, postcode, a, b, side, parity, geom))
        batch.append((rowid, s["name"], s["city"], s["county"], to_int(s["bbox"][1]), to_int(s["bbox"][0]),
                      to_int(s["bbox"][3]), to_int(s["bbox"][2]), to_int(s["lat"]), to_int(s["lon"]),
                      cell(s["lat"], s["lon"])))
        # The county too: rural roads often have no city, and the same numbered road name repeats
        # across a state ("36th Avenue Northwest"), so "36th Ave NW, Ward County" must work.
        doc("street", rowid, s["name"], s["city"], county_name.get(s["county"]))
    db.executemany("INSERT INTO street VALUES (?,?,?,?,?,?,?,?,?,?,?)", batch)
    counts["street"] = len(batch)
    counts["street_from_tiger"] = len(extra_streets)
    db.executemany("INSERT INTO range (street_id, postcode, from_number, to_number, side, parity, geom) "
                   "VALUES (?,?,?,?,?,?,?)", ranges)
    assert len(ranges) == range_count
    counts["range"] = len(ranges)
    counts["tiger_segments"] = len(tiger)
    counts["tiger_segments_matched"] = matched

    log(f"search index: {len(docs):,} rows")
    docs.sort()
    db.executemany("INSERT INTO search (docid, text) VALUES (?, ?)", docs)
    db.execute("INSERT INTO search (search) VALUES ('optimize')")
    db.executescript(INDEX_SQL)

    meta = {
        "schema": str(args.schema),
        "state": args.state,
        "osm_date": args.osm_date,
        "tiger_year": str(args.tiger_year or ""),
        "built": args.built,
        "buffer_km": str(args.buffer_km),
        "coord_scale": str(COORD_SCALE),
        "cell_degrees": str(CELL_DEGREES),
        "cell_columns": str(CELL_COLUMNS),
        "docid": "rowid * 8 + table code; " + ", ".join(f"{k}={v}" for k, v in TABLE_CODES.items()),
        "attribution": "© OpenStreetMap contributors; US Census Bureau TIGER/Line",
        "licence": "ODbL-1.0",
    }
    db.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
    db.executemany("INSERT INTO county VALUES (?, ?)", [(v, k) for k, v in county_id.ids.items()])
    db.commit()
    log("vacuum")
    db.execute("VACUUM")
    db.close()
    counts["bytes"] = db_path.stat().st_size
    return counts


def group_streets(ways):
    """Named street ways -> one street per name, city and ~5 km square."""
    groups = defaultdict(list)
    for name, mx, my, x0, y0, x1, y1, city, county in ways:
        groups[group_key(name, city, mx, my)].append((mx, my, x0, y0, x1, y1, county))
    streets = []
    for (name, city, gx, gy), members in groups.items():
        x0 = min(m[2] for m in members)
        y0 = min(m[3] for m in members)
        x1 = max(m[4] for m in members)
        y1 = max(m[5] for m in members)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        mid = min(members, key=lambda m: (m[0] - cx) ** 2 + (m[1] - cy) ** 2)
        streets.append({"name": name, "city": city, "county": mid[6], "bbox": (x0, y0, x1, y1),
                        "lon": mid[0], "lat": mid[1], "ranges": [],
                        "key": (name, city, gx, gy)})
    return streets


def group_key(name, city, mx, my):
    return name, city, math.floor(mx / STREET_GROUP_DEG[0]), math.floor(my / STREET_GROUP_DEG[1])


def tiger_ranges(tiger, streets, labeller, county_id):
    """TIGER segments -> ranges, each attached to the OSM street row it matches (by name, nearby), or
    to a new street row made from TIGER segments with no OSM street nearby."""
    if not tiger:
        return 0, [], 0
    by_key = defaultdict(list)
    for s in streets:
        by_key[name_key(s["name"])].append(s)
    mids = [r["coords"][len(r["coords"]) // 2] for r in tiger]
    city, county = labeller.label([m[0] for m in mids], [m[1] for m in mids])
    county = county_id(county)
    unmatched, unmatched_ranges, matched, count = [], [], 0, 0
    for r, (mx, my), c, co in zip(tiger, mids, city, county):
        name = r["name"]
        street = None
        best = None
        for s in by_key.get(name_key(name), ()):
            x0, y0, x1, y1 = s["bbox"]
            if x0 - TIGER_MATCH_DEG <= mx <= x1 + TIGER_MATCH_DEG and y0 - TIGER_MATCH_DEG <= my <= y1 + TIGER_MATCH_DEG:
                # Of several pieces of the street, the one whose box is nearest the segment.
                d = max(x0 - mx, 0, mx - x1) + max(y0 - my, 0, my - y1)
                if best is None or d < best:
                    street, best = s, d
        line = LineString(r["coords"]).simplify(0.00001)
        geom = encode_line(list(line.coords))
        sides = []
        for side in ("l", "r"):
            a, b = r.get(side + "f"), r.get(side + "t")
            if a is None or b is None:
                continue
            parity = parity_name(r.get("p" + side), a, b)
            sides.append((r.get("z" + side), a, b, side.upper(), parity, geom))
        count += len(sides)
        if street:
            matched += 1
            street["ranges"] += sides
        else:
            xs = [p[0] for p in r["coords"]]
            ys = [p[1] for p in r["coords"]]
            unmatched.append((name, mx, my, min(xs), min(ys), max(xs), max(ys), c, co))
            unmatched_ranges.append((group_key(name, c, mx, my), sides))
    extra = group_streets(unmatched)
    by_group = {s["key"]: s for s in extra}
    for key, sides in unmatched_ranges:
        by_group[key]["ranges"] += sides
    log(f"TIGER: {matched:,} of {len(tiger):,} segments matched to an OpenStreetMap street; "
        f"{count:,} ranges")
    return count, extra, matched


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--pbf", required=True)
    p.add_argument("--boundaries", required=True)
    p.add_argument("--relations", required=True)
    p.add_argument("--area", required=True)
    p.add_argument("--tiger", nargs="*", default=[])
    p.add_argument("--tiger-year", default="")
    p.add_argument("--out", required=True)
    p.add_argument("--state", required=True)
    p.add_argument("--osm-date", required=True)
    p.add_argument("--built", required=True)
    p.add_argument("--schema", type=int, required=True)
    p.add_argument("--buffer-km", required=True)
    args = p.parse_args()
    counts = build(args)
    counts = {k: v for k, v in counts.items() if v is not None}
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
