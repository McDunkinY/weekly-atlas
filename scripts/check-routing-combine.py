#!/usr/bin/env python3
"""Checks that routing packs cut from one graph combine.

  check-routing-combine.py --packs <dir> --profile full|drive --config <valhalla.json> \
      [--route "<id>+<id>:<lon>,<lat>:<lon>,<lat>:<name>" ...]

1. Tiles: every pair of packs of this profile in --packs that share a tile must hold the same bytes
   for it (same SHA-256), so unpacking one over the other changes nothing.
2. Routes: for each --route, the named packs are unpacked into one empty folder and a car route is
   asked for between the two points, which should lie more than the buffer past the state line on
   each side. The route must be found. The same route is also tried on each pack alone, which is
   reported but not required to fail (a pack's whole tiles can reach a little past its buffer).

--config is a Valhalla config (the one the tiles were built with); only its tile_dir is changed.
Runs valhalla_service from the pinned Docker image, or from PATH with VALHALLA_LOCAL=1.
Exits non-zero if any check fails.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def env():
    out = {}
    for line in (ROOT / "routing" / "valhalla.env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def tile_hashes(archive):
    hashes = {}
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar:
            if m.isfile():
                h = hashlib.sha256()
                f = tar.extractfile(m)
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
                hashes[m.name.lstrip("./")] = h.hexdigest()
    return hashes


def route(config, tile_dir, a, b):
    """Car route length in km, or None."""
    cfg = json.loads(Path(config).read_text())
    cfg["mjolnir"]["tile_dir"] = "/data/tiles" if not os.environ.get("VALHALLA_LOCAL") else str(tile_dir)
    cfg["mjolnir"]["tile_extract"] = ""
    cfg_path = Path(tile_dir).parent / "check.json"
    cfg_path.write_text(json.dumps(cfg))
    req = json.dumps({"locations": [{"lon": a[0], "lat": a[1]}, {"lon": b[0], "lat": b[1]}],
                      "costing": "auto", "units": "kilometers"})
    if os.environ.get("VALHALLA_LOCAL"):
        cmd = ["valhalla_service", str(cfg_path), "route", req]
    else:
        cmd = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp",
               "-v", f"{Path(tile_dir).parent}:/data", env()["VALHALLA_IMAGE"],
               "valhalla_service", "/data/check.json", "route", req]
    r = subprocess.run(cmd, capture_output=True, text=True)
    try:
        # The pip wheel's wrapper prints a line of its own before the JSON.
        return json.loads(r.stdout.strip().splitlines()[-1])["trip"]["summary"]["length"]
    except Exception:
        return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--packs", required=True, type=Path)
    p.add_argument("--profile", required=True, choices=["full", "drive"])
    p.add_argument("--config", required=True)
    p.add_argument("--route", action="append", default=[])
    args = p.parse_args()
    args.packs = args.packs.resolve()
    suffix = "-valhalla.tar.gz" if args.profile == "full" else "-valhalla-drive.tar.gz"
    archives = {f.name[: -len(suffix)]: f for f in sorted(args.packs.glob("*" + suffix))
                if not (args.profile == "full" and f.name.endswith("-valhalla-drive.tar.gz"))}
    failures = []

    hashes = {sid: tile_hashes(f) for sid, f in archives.items()}
    for a, b in combinations(sorted(hashes), 2):
        shared = hashes[a].keys() & hashes[b].keys()
        if not shared:
            continue
        differ = [t for t in shared if hashes[a][t] != hashes[b][t]]
        if differ:
            failures.append(f"{a} and {b}: {len(differ)} of {len(shared)} shared tiles differ, e.g. {sorted(differ)[:3]}")
        else:
            print(f"{args.profile}: {a} and {b} share {len(shared)} tiles, all identical")

    for spec in args.route:
        ids, start, end, name = spec.split(":", 3)
        ids = ids.split("+")
        a = tuple(float(v) for v in start.split(","))
        b = tuple(float(v) for v in end.split(","))
        missing = [i for i in ids if i not in archives]
        if missing:
            failures.append(f"{name}: no {args.profile} pack for {', '.join(missing)}")
            continue
        alone = {}
        for subset in [[i] for i in ids] + [ids]:
            with tempfile.TemporaryDirectory(dir=args.packs) as tmp:
                tiles = Path(tmp) / "tiles"
                tiles.mkdir()
                for i in subset:
                    subprocess.run(["tar", "-xzf", str(archives[i]), "-C", str(tiles)], check=True)
                km = route(args.config, tiles, a, b)
            if len(subset) == 1:
                alone[subset[0]] = km
            elif km is None:
                failures.append(f"{name}: no route with {' + '.join(ids)} unpacked together")
            else:
                note = ", ".join(f"{i} alone: {'%.1f km' % v if v else 'no route'}" for i, v in alone.items())
                print(f"{args.profile}: {name} with {' + '.join(ids)}: {km:.1f} km ({note})")

    for f in failures:
        print(f"::error::{f}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
