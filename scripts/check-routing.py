#!/usr/bin/env python3
"""Checks this week's routing graph and the packs cut from it. Each failure is appended to --failures.

  check-routing.py points --tiles <dir> --config <valhalla.json> --profile full|drive --failures <file> <ids...>
    On the whole graph, before cutting: a car route at each state's check point (states/catalog.json),
    and with the full profile also a walking and a cycling route.

  check-routing.py packs --packs <dir> --config <valhalla.json> --profile full|drive --failures <file>
      [--checks routing/combine-checks.txt] [--previous <last week's index.json>] <ids...>
    On the archives as published:
    1. Every two neighbouring states' packs hold the same bytes (SHA-256) for each tile they share,
       so unpacking one over the other changes nothing.
    2. Each line of --checks: its packs are unpacked together into one empty folder and must give a
       car route between its two points, which lie more than the buffer past the state lines. The
       route is also tried on each pack alone; that is only reported.
    3. No pack is more than 30% smaller than last week's of the same profile and Valhalla version.

--config is the Valhalla config the tiles were built with; only its tile_dir is changed. Runs
valhalla_service from the pinned Docker image, or from PATH with VALHALLA_LOCAL=1.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL = bool(os.environ.get("VALHALLA_LOCAL"))


def env():
    out = {}
    for line in (ROOT / "routing" / "valhalla.env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def suffix(profile):
    return "-valhalla.tar.gz" if profile == "full" else "-valhalla-drive.tar.gz"


class Router:
    """Runs valhalla_service route requests on one tile directory."""

    def __init__(self, config, tile_dir):
        self.tile_dir = Path(tile_dir).resolve()
        self.cfg_path = self.tile_dir.parent / f"check-{self.tile_dir.name}.json"
        cfg = json.loads(Path(config).read_text())
        cfg["mjolnir"]["tile_dir"] = str(self.tile_dir) if LOCAL else f"/data/{self.tile_dir.name}"
        cfg["mjolnir"]["tile_extract"] = ""
        cfg["mjolnir"]["traffic_extract"] = ""
        self.cfg_path.write_text(json.dumps(cfg))
        self.image = None if LOCAL else env()["VALHALLA_IMAGE"]

    def km(self, a, b, costing="auto", search_cutoff=None):
        """Route length in km, or None."""
        end = {"lon": b[0], "lat": b[1]}
        if search_cutoff:
            end["search_cutoff"] = search_cutoff
        req = json.dumps({"locations": [{"lon": a[0], "lat": a[1]}, end], "costing": costing,
                          "units": "kilometers"})
        if LOCAL:
            cmd = ["valhalla_service", str(self.cfg_path), "route", req]
        else:
            cmd = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
                   "-v", f"{self.tile_dir.parent}:/data", self.image,
                   "valhalla_service", f"/data/{self.cfg_path.name}", "route", req]
        r = subprocess.run(cmd, capture_output=True, text=True)
        try:
            # The pip wheel's wrapper prints a line of its own before the JSON.
            return json.loads(r.stdout.strip().splitlines()[-1])["trip"]["summary"]["length"]
        except Exception:
            return None


def catalog():
    return {s["id"]: s for s in json.loads((ROOT / "states" / "catalog.json").read_text())["states"]}


def points(args, fail):
    cat = catalog()
    router = Router(args.config, args.tiles)
    costings = ["auto"] + (["pedestrian", "bicycle"] if args.profile == "full" else [])
    for sid in args.ids:
        lon, lat = cat[sid]["check_point"]
        to = (round(lon + 0.02, 5), round(lat + 0.01, 5))
        for costing in costings:
            km = router.km((lon, lat), to, costing)
            if km is None:
                fail(f"{sid}: no {costing} route at the check point {lon},{lat}")
            else:
                print(f"{args.profile}: {sid} {costing} route at the check point ok ({km} km)")


def tile_hashes(archive):
    hashes = {}
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar:
            if m.isfile():
                h = hashlib.sha256()
                f = tar.extractfile(m)
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
                hashes[m.name[2:] if m.name.startswith("./") else m.name] = h.hexdigest()
    return hashes


def packs(args, fail):
    cat = catalog()
    args.packs = args.packs.resolve()
    end = suffix(args.profile)
    archives = {sid: args.packs / f"{sid}{end}" for sid in args.ids if (args.packs / f"{sid}{end}").exists()}

    # 1. Shared tiles are identical.
    with ProcessPoolExecutor(max_workers=os.cpu_count()) as pool:
        hashes = dict(zip(archives, pool.map(tile_hashes, archives.values())))
    pairs = sorted({tuple(sorted((a, b))) for a in archives for b in cat[a]["neighbours"] if b in archives})
    for a, b in pairs:
        shared = hashes[a].keys() & hashes[b].keys()
        differ = sorted(t for t in shared if hashes[a][t] != hashes[b][t])
        if differ:
            fail(f"{a} and {b}: {len(differ)} of {len(shared)} shared tiles differ, e.g. {differ[:3]}")
        else:
            print(f"{args.profile}: {a} and {b} share {len(shared)} tiles, all identical")
    if not pairs:
        print(f"{args.profile}: no two neighbouring packs to compare")

    # 2. Routes across packs unpacked together.
    if args.checks:
        for line in Path(args.checks).read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            ids, start, finish, name = line.split(None, 3)
            ids = ids.split("+")
            if not all(i in args.ids for i in ids):
                print(f"{args.profile}: {name}: skipped, not every state has packs")
                continue
            missing = [i for i in ids if i not in archives]
            if missing:
                fail(f"{name}: no pack for {', '.join(missing)}")
                continue
            a = tuple(float(v) for v in start.split(","))
            b = tuple(float(v) for v in finish.split(","))
            alone = {}
            for subset in [[i] for i in ids] + [ids]:
                with tempfile.TemporaryDirectory(dir=args.packs) as tmp:
                    tiles = Path(tmp) / "tiles"
                    tiles.mkdir()
                    for i in subset:
                        subprocess.run(["tar", "-xzf", str(archives[i]), "-C", str(tiles)], check=True)
                    km = Router(args.config, tiles).km(a, b)
                if len(subset) == 1:
                    alone[subset[0]] = km
                elif km is None:
                    fail(f"{name}: no route with {' + '.join(ids)} unpacked together")
                else:
                    note = ", ".join(f"{i} alone: {'%.1f km' % v if v else 'no route'}" for i, v in alone.items())
                    print(f"{args.profile}: {name} with {' + '.join(ids)} together: {km:.1f} km ({note})")

    # 3. Not much smaller than last week's.
    if args.previous:
        version = env()["VALHALLA_VERSION"]
        old = {}
        for s in json.loads(Path(args.previous).read_text()).get("states", []):
            for p in (s.get("parts") or {}).get("routing") or []:
                if p.get("profile") == args.profile and p.get("valhalla") == version:
                    old[s["id"]] = p["bytes"]
        for sid, f in archives.items():
            size = f.stat().st_size
            if sid in old and size < old[sid] * 0.7:
                fail(f"{f.name} is {size:,} bytes, more than 30% smaller than last week's {old[sid]:,}")


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("points")
    pp.add_argument("--tiles", required=True, type=Path)
    pk = sub.add_parser("packs")
    pk.add_argument("--packs", required=True, type=Path)
    pk.add_argument("--checks")
    pk.add_argument("--previous")
    for s in (pp, pk):
        s.add_argument("--config", required=True)
        s.add_argument("--profile", required=True, choices=["full", "drive"])
        s.add_argument("--failures", required=True)
        s.add_argument("ids", nargs="+")
    args = p.parse_args()

    failed = []

    def fail(msg):
        print(f"::error::{msg}", flush=True)
        failed.append(msg)
        with open(args.failures, "a") as f:
            f.write(msg + "\n")

    points(args, fail) if args.cmd == "points" else packs(args, fail)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
