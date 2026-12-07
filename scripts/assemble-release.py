#!/usr/bin/env python3
"""Puts this week's release together in release/.

  assemble-release.py --tag 2026-12-07 --built 2026-12-07T06:00:00Z --ids "washington idaho oregon"

Reads dist/<id>.result.json and dist/<id>.pmtiles for every state that built and passed its
checks. A state that didn't is carried forward: last week's file is downloaded from the latest
release, checked against last week's index.json, and listed with its older osm_date. Writes
release/index.json, release/<id>.pmtiles, release/SHA256SUMS and release-notes.md.
release/states.geojson must already exist (it's written by `Main outlines`).

Routing packs (states/routing.txt) come in two sets, full and driving only, each cut from one graph
of the whole US by scripts/build-routing.sh: dist/routing-<profile>.json, dist/<id>-valhalla.tar.gz
(full) and dist/<id>-valhalla-drive.tar.gz (driving only). A set is published or carried forward as a
whole, so the packs of a profile always combine: if this week's failed, last week's packs of that
profile are carried forward for every state, but only if they were built with the same Valhalla
version (routing/valhalla.env), because apps must run the version the packs were built with.
Otherwise that week has no packs of that profile. release/<id>-valhalla.json lists the state's
published packs.

Offline search files (states/places.txt) are handled state by state, like the maps: dist/<id>.places.json
and dist/<id>-places.sqlite.gz.
A file that failed its checks is carried forward only if last week's has the same schema
(places/places.env), because apps read the tables by that layout.
"""
import argparse
import hashlib
import json
import os
import shutil
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ATTRIBUTION = "© OpenMapTiles © OpenStreetMap contributors"
FORMAT = 1


def read_env(path):
    env = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k] = v
    return env


def routing_states(name="routing.txt"):
    ids = []
    for line in (ROOT / "states" / name).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            ids.append(line)
    return ids


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url, dest=None):
    req = urllib.request.Request(url, headers={"User-Agent": "weekly-atlas release"})
    with urllib.request.urlopen(req, timeout=600) as resp:
        if dest is None:
            return resp.read()
        with open(dest, "wb") as f:
            shutil.copyfileobj(resp, f, 1 << 20)


def schema_name(version):
    if not version:
        return None
    major_minor = ".".join(version.split(".")[:2])
    return f"openmaptiles-{major_minor}"


def human(n):
    for unit in ["B", "KB", "MB", "GB"]:
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024


PROFILES = ("full", "drive")


def routing_sets(dist, out, latest, previous, valhalla, want):
    """This week's routing packs, one set per profile, all cut from one graph so they combine.

    A profile whose build or checks failed is carried forward as a whole: last week's packs of that
    profile for every state, so the published packs of a profile always come from one graph. Last
    week's set is only carried forward if it was built with the same Valhalla version.

    Returns ({state id: [packs]}, {profile: "built" | "carried" | "missing"})."""
    by_state = {sid: [] for sid in want}
    status = {}
    previous_states = {s["id"]: s for s in (previous or {}).get("states", [])}
    for profile in PROFILES:
        result_file = dist / f"routing-{profile}.json"
        r = json.loads(result_file.read_text()) if result_file.exists() else None
        fresh = None
        if r is None:
            print(f"::warning::no {profile} routing packs were built this week")
        elif r["failures"]:
            print(f"::warning::{profile} routing packs failed their checks: {'; '.join(r['failures'])}")
        elif r["valhalla"] != valhalla:
            print(f"::warning::{profile} routing packs were built with Valhalla {r['valhalla']}, not {valhalla}")
        else:
            fresh = {p["id"]: p for p in r["packs"]}
            if set(want) - set(fresh):
                print(f"::warning::{profile}: no pack for {', '.join(sorted(set(want) - set(fresh)))}")
                fresh = None
        if fresh is not None:
            for sid in want:
                p = fresh[sid]
                src = dist / p["file"]
                if sha256(src) != p["sha256"]:
                    sys.exit(f"{sid}: {p['file']} checksum changed between build and publish")
                shutil.move(src, out / p["file"])
                by_state[sid].append({
                    "profile": profile,
                    "file": p["file"],
                    "bytes": p["bytes"],
                    "unpacked_bytes": p["unpacked_bytes"],
                    "sha256": p["sha256"],
                    "format": "valhalla-tiles-tar-gz",
                    "valhalla": r["valhalla"],
                    "graph_id": r["graph_id"],
                    "built": r["built"],
                    "osm_date": r["osm_date"],
                    "tiles": p["tiles"],
                    "buffer_km": r["buffer_km"],
                })
            status[profile] = "built"
            continue
        old = {}
        for sid in want:
            for p in ((previous_states.get(sid) or {}).get("parts") or {}).get("routing") or []:
                if isinstance(p, dict) and p.get("profile") == profile:
                    old[sid] = p
        versions = {p.get("valhalla") for p in old.values()}
        if not old or versions != {valhalla}:
            print(f"::warning::no {profile} routing packs with Valhalla {valhalla} to carry forward "
                  f"(last week's: {sorted(map(str, versions))}); published without them")
            status[profile] = "missing"
            continue
        print(f"carrying forward last week's {profile} routing packs ({len(old)} states)")
        for sid, p in old.items():
            dest = out / p["file"]
            fetch(latest + p["file"], dest)
            if sha256(dest) != p["sha256"]:
                sys.exit(f"{sid}: last week's {p['file']} doesn't match last week's index.json")
            p = dict(p)
            p["carried_forward"] = True
            by_state[sid].append(p)
        status[profile] = "carried"
    return by_state, status


def places_part(sid, dist, out, latest, previous_entry, schema):
    """This week's search file for a state, or last week's if this week's failed and has the same
    schema. Returns (part or None, "built" | "carried" | "missing")."""
    result_file = dist / f"{sid}.places.json"
    if result_file.exists():
        r = json.loads(result_file.read_text())
        if r["failures"]:
            print(f"::warning::{sid} {r['file']} failed its checks: {'; '.join(r['failures'])}")
        elif r["schema"] != schema:
            print(f"::warning::{sid} {r['file']} has schema {r['schema']}, not {schema}")
        else:
            src = dist / r["file"]
            if sha256(src) != r["sha256"]:
                sys.exit(f"{sid}: {r['file']} checksum changed between build and publish")
            shutil.move(src, out / r["file"])
            return {
                "file": r["file"],
                "bytes": r["bytes"],
                "unpacked_bytes": r["unpacked_bytes"],
                "sha256": r["sha256"],
                "format": "sqlite-fts4-gz",
                "attribution": "© OpenStreetMap contributors; US Census Bureau TIGER/Line",
                "schema": r["schema"],
                "osm_date": r["osm_date"],
                "tiger_year": r["tiger_year"],
                "built": r["built"],
                "buffer_km": r["buffer_km"],
                "rows": {k: r["rows"][k] for k in ("addr", "range", "poi", "place", "street") if k in r["rows"]},
            }, "built"
    else:
        print(f"::warning::{sid}: no search file was built this week")
    old = ((previous_entry or {}).get("parts") or {}).get("places")
    if not old:
        print(f"::warning::{sid}: no earlier search file to carry forward; published without one")
        return None, "missing"
    if old.get("schema") != schema:
        print(f"::warning::{sid}: last week's {old['file']} has schema {old.get('schema')}, not {schema}; "
              "not carried forward")
        return None, "missing"
    print(f"{sid}: carrying forward last week's {old['file']} ({old['osm_date']})")
    dest = out / old["file"]
    fetch(latest + old["file"], dest)
    if sha256(dest) != old["sha256"]:
        sys.exit(f"{sid}: last week's {old['file']} doesn't match last week's index.json")
    old = dict(old)
    old["carried_forward"] = True
    return old, "carried"


def places_notes(states, base, tag, missing, catalog, buffer_km):
    with_places = [s for s in states if s["parts"].get("places")]
    if not with_places and not missing:
        return []
    rows = []
    for s in with_places:
        p = s["parts"]["places"]
        note = " (last week's, this week's build failed)" if p.get("carried_forward") else ""
        n = p.get("rows", {})
        rows.append(
            f"| {s['name']} | [`{p['file']}`]({base}/download/{tag}/{p['file']}) | "
            f"{human(p['bytes'])} ({p['bytes']:,} bytes) | {human(p['unpacked_bytes'])} | "
            f"{n.get('addr', 0):,} | {n.get('range', 0):,} | {p['osm_date']}, TIGER/Line {p.get('tiger_year')}{note} |"
        )
    notes = [
        "### Offline search",
        "",
        f"Each state's addresses, places, businesses and streets, plus about {buffer_km} km into its "
        "neighbours, as a gzipped SQLite file with a full-text (FTS4) index, for searching on the device "
        "with no server. House numbers that OpenStreetMap doesn't have are placed along the street from "
        "US Census Bureau TIGER/Line address ranges. See the README for the tables.",
        "",
        "| State | File | Download | Unpacked | Address points | House number ranges | Data from |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        *rows,
    ]
    if missing:
        notes += ["", "Search files missing this week (failed, nothing with this schema to carry forward): "
                  + ", ".join(catalog[sid]["name"] for sid in missing)]
    notes += [
        "",
        "Search data © OpenStreetMap contributors, under the ODbL, with address ranges from the US Census "
        "Bureau's TIGER/Line Shapefiles (public domain; this project is not endorsed by the Census "
        "Bureau). Placed house numbers are estimates: **don't rely on them for emergencies or navigation "
        "safety**.",
        "",
    ]
    return notes


def write_manifest(sid, packs, out, tz):
    """<id>-valhalla.json: the state's published routing packs, as listed in index.json."""
    manifest = {
        "id": sid,
        "elevation": False,
        "transit": False,
        "timezones": f"timezone-boundary-builder {tz}",
        "attribution": "© OpenStreetMap contributors",
        "licence": "ODbL-1.0",
        "packs": packs,
    }
    name = f"{sid}-valhalla.json"
    (out / name).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n")
    return name


def routing_notes(states, previous, valhalla, buffer_km, base, tag, status):
    with_routing = [s for s in states if s["parts"].get("routing")]
    if not with_routing and not status:
        return [], []
    banner, notes = [], []
    old_versions = sorted({
        p.get("valhalla")
        for s in (previous or {}).get("states", [])
        for p in (s.get("parts", {}).get("routing") or [])
        if isinstance(p, dict)
    } - {valhalla, None})
    if old_versions:
        banner += [
            f"> **Routing packs moved to Valhalla {valhalla}** (last release: {', '.join(old_versions)}). "
            f"Apps must route with Valhalla {valhalla} to read this week's packs. Keep last week's packs "
            "until the app is updated.",
            "",
        ]
    graphs = sorted({p["graph_id"] for s in with_routing for p in s["parts"]["routing"] if p.get("graph_id")})
    rows = []
    for s in with_routing:
        for p in s["parts"]["routing"]:
            kind = "Full" if p["profile"] == "full" else "Driving only"
            note = " (last week's, this week's build failed)" if p.get("carried_forward") else ""
            rows.append(
                f"| {s['name']} | {kind} | [`{p['file']}`]({base}/download/{tag}/{p['file']}) | "
                f"{human(p['bytes'])} ({p['bytes']:,} bytes) | {human(p['unpacked_bytes'])} | "
                f"{p['tiles']:,} | {p['osm_date']}{note} |"
            )
    notes += [
        f"### Routing packs (Valhalla {valhalla})",
        "",
        f"Offline routing tiles for [Valhalla](https://github.com/valhalla/valhalla) {valhalla}, covering "
        f"each state and about {buffer_km} km into its neighbours, as `.tar.gz` archives that unpack "
        "straight into a Valhalla tile directory. **Full** routes cars, walking and cycling; "
        "**driving only** leaves out ways only usable on foot or by bicycle. No elevation or transit. "
        "Each state's `<state>-valhalla.json` lists its packs.",
        "",
        *([f"**Packs combine.** Each profile's packs are cut from one graph of the whole US "
           f"(`graph_id` {', '.join(f'`{g}`' for g in graphs)}): unpack any packs with the same `graph_id` "
           "into one folder to route across state lines.", ""] if graphs else []),
        "| State | Pack | File | Download | Unpacked | Tiles | OpenStreetMap data from |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        *rows,
    ]
    names = {"full": "full", "drive": "driving-only"}
    carried = [names[p] for p, v in status.items() if v == "carried"]
    missing = [names[p] for p, v in status.items() if v == "missing"]
    if carried:
        notes += ["", f"This week's {' and '.join(carried)} packs failed their checks, so last week's are "
                  "published again for every state, so each profile's packs still come from one build."]
    if missing:
        notes += ["", f"No {' or '.join(missing)} packs this week: the build failed and there were none with "
                  f"Valhalla {valhalla} to carry forward."]
    notes += [
        "",
        "Routing data © OpenStreetMap contributors, under the ODbL. Time zones from "
        "[timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder) (ODbL). "
        "Built with Valhalla (MIT licence). Directions come from volunteer-made data and can be wrong: "
        "**don't rely on them for navigation safety**.",
        "",
    ]
    return banner, notes


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tag", required=True)
    p.add_argument("--built", required=True)
    p.add_argument("--ids", required=True)
    p.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "McDunkinY/weekly-atlas"))
    p.add_argument("--dist", default="dist")
    p.add_argument("--out", default="release")
    args = p.parse_args()

    catalog = {s["id"]: s for s in json.loads((ROOT / "states" / "catalog.json").read_text())["states"]}
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    dist = Path(args.dist)
    latest = f"https://github.com/{args.repo}/releases/latest/download/"

    routing_env = read_env(ROOT / "routing" / "valhalla.env")
    valhalla = routing_env["VALHALLA_VERSION"]
    want_routing = routing_states()
    want_places = routing_states("places.txt")
    places_env = read_env(ROOT / "places" / "places.env")
    places_schema = int(places_env["PLACES_SCHEMA"])

    outlines = json.loads((out / "states.geojson").read_text())
    bbox = {f["properties"]["id"]: f["bbox"] for f in outlines["features"]}

    previous = None
    try:
        previous = json.loads(fetch(latest + "index.json"))
        print(f"last release built {previous.get('built')}")
    except Exception as e:  # first release, or GitHub unavailable
        print(f"no previous index.json ({e})")
    previous_states = {s["id"]: s for s in (previous or {}).get("states", [])}

    states, built, carried, missing = [], [], [], []
    places_status = {"built": [], "carried": [], "missing": []}
    for sid in args.ids.split():
        info = catalog[sid]
        result_file = dist / f"{sid}.result.json"
        if result_file.exists() and not json.loads(result_file.read_text())["failures"]:
            r = json.loads(result_file.read_text())
            src = dist / r["file"]
            if sha256(src) != r["sha256"]:
                sys.exit(f"{sid}: checksum changed between build and publish")
            shutil.move(src, out / r["file"])
            entry = {
                "id": sid,
                "name": info["name"],
                "iso": info["iso"],
                "osm_date": r["osm_date"],
                "bounds": bbox[sid],
                "parts": {
                    "map": {
                        "file": r["file"],
                        "bytes": r["bytes"],
                        "sha256": r["sha256"],
                        "schema": schema_name(r["schema_version"]),
                        "extras": r["extras"],
                        "minzoom": 0,
                        "maxzoom": 14,
                    }
                },
            }
            built.append(sid)
        elif sid in previous_states:
            entry = json.loads(json.dumps(previous_states[sid]))
            entry["parts"].pop("routing", None)  # decided on its own below
            entry["parts"].pop("places", None)
            entry["carried_forward"] = True
            part = entry["parts"]["map"]
            dest = out / part["file"]
            print(f"{sid}: carrying forward last week's {part['file']} ({entry['osm_date']})")
            fetch(latest + part["file"], dest)
            if sha256(dest) != part["sha256"]:
                sys.exit(f"{sid}: last week's file doesn't match last week's index.json")
            if sid in bbox:
                entry["bounds"] = bbox[sid]
            carried.append(sid)
        else:
            print(f"::warning::{sid} failed and has no earlier release to carry forward; it is left out")
            missing.append(sid)
            continue
        if sid in want_places:
            part, status = places_part(sid, dist, out, latest, previous_states.get(sid), places_schema)
            if part:
                entry["parts"]["places"] = part
            places_status[status].append(sid)
        states.append(entry)

    if not built:
        sys.exit("no state built this week; not publishing")

    # Routing packs, for the states in this release.
    routed = [s["id"] for s in states if s["id"] in want_routing]
    routing_status = {}
    if routed:
        packs_by_state, routing_status = routing_sets(dist, out, latest, previous, valhalla, routed)
        for s in states:
            packs = packs_by_state.get(s["id"])
            if packs:
                s["parts"]["routing"] = packs
                write_manifest(s["id"], packs, out, routing_env["TIMEZONES_VERSION"])

    # Outlines only for states that are in the release.
    included = {s["id"] for s in states}
    outlines["features"] = [f for f in outlines["features"] if f["properties"]["id"] in included]
    (out / "states.geojson").write_text(json.dumps(outlines, separators=(",", ":")))

    index = {
        "format": FORMAT,
        "built": args.built,
        "attribution": ATTRIBUTION,
        "states": states,
    }
    (out / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n")

    files = sorted(f for f in out.iterdir() if f.is_file() and f.name != "SHA256SUMS")
    (out / "SHA256SUMS").write_text("".join(f"{sha256(f)}  {f.name}\n" for f in files))

    base = f"https://github.com/{args.repo}/releases"
    rows = []
    for s in states:
        m = s["parts"]["map"]
        note = " (last week's, this week's build failed)" if s.get("carried_forward") else ""
        rows.append(
            f"| {s['name']} | [`{m['file']}`]({base}/download/{args.tag}/{m['file']}) | "
            f"{human(m['bytes'])} | {s['osm_date']}{note} |"
        )
    notes = [
        f"Weekly build of {args.tag}. Data © OpenStreetMap contributors, available under the "
        "[Open Database Licence](https://www.openstreetmap.org/copyright).",
        "",
        "| State | File | Size | OpenStreetMap data from |",
        "| --- | --- | --- | --- |",
        *rows,
        "",
        f"Apps should read [`index.json`]({base}/latest/download/index.json) from the latest release. "
        "Checksums are in `index.json` and `SHA256SUMS`.",
        "",
        "**Attribution.** Anyone showing these maps must show: "
        "[© OpenMapTiles](https://openmaptiles.org/) "
        "[© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)",
        "",
        "Built with [Planetiler](https://github.com/onthegomap/planetiler) from "
        "[Geofabrik](https://download.geofabrik.de/) extracts, with "
        "[Natural Earth](https://www.naturalearthdata.com/) (public domain) and "
        "[OSM water polygons](https://osmdata.openstreetmap.de/data/water-polygons.html). "
        "See the [README](https://github.com/" + args.repo + "#credits) for full credits.",
        "",
        "_OpenStreetMap is a trademark of the OpenStreetMap Foundation. This project is not endorsed by "
        "or affiliated with the OpenStreetMap Foundation. Provided as is, with no warranty; don't rely "
        "on it for navigation safety._",
    ]
    if missing:
        notes += ["", "Not in this release (failed, nothing to carry forward): " + ", ".join(missing)]
    banner, routing_section = routing_notes(states, previous, valhalla, routing_env["ROUTING_BUFFER_KM"], base, args.tag,
                                            routing_status)
    after = next(i for i, l in enumerate(notes) if l.startswith("Apps should read")) + 2
    places_section = places_notes(states, base, args.tag, places_status["missing"], catalog,
                                  places_env["PLACES_BUFFER_KM"])
    notes = banner + notes[:after] + routing_section + places_section + notes[after:]
    Path("release-notes.md").write_text("\n".join(notes) + "\n")

    print(json.dumps(index, indent=2))
    print(f"built: {built}, carried forward: {carried}, left out: {missing}")
    print(f"routing packs: {routing_status}")
    print(f"search files built: {places_status['built']}, carried forward: {places_status['carried']}, "
          f"left out: {places_status['missing']}")


if __name__ == "__main__":
    main()
