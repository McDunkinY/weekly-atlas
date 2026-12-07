#!/usr/bin/env python3
"""Cuts each state's routing pack from one Valhalla tile directory built for a large area.

  cut-routing-packs.py --tiles <dir> --profile full|drive --graph-id <id> --buffer-km 25 \
      --polys <dir with <id>.poly> --out <dir> [--osm-date <iso>] [--keep <ids>] <state ids...>

A state's pack holds every tile whose square touches the state's outline widened by --buffer-km.
Because every pack is cut from the same tiles, two packs of the same graph_id that share a tile hold
the same bytes for it, so any set of them can be unpacked into one folder and routed across.

For each state, writes to --out:
  <id>-valhalla.tar.gz (full) or <id>-valhalla-drive.tar.gz (drive): the tiles in Valhalla's own
    layout (./0/..., ./1/..., ./2/...), sorted, with no owners or times, so the same tiles always
    give the same archive. Unpacks straight into mjolnir.tile_dir.
  <id>.<profile>.pack.json: bytes, unpacked bytes, SHA-256, tile counts and graph_id.
Archives of states not in --keep are deleted once measured (for dry runs short of disk).
"""
import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from shapely import STRtree, prepared
from shapely.geometry import box

HERE = Path(__file__).resolve().parent
# Valhalla's tile hierarchy: level -> tile size in degrees (baldr/tilehierarchy.h).
LEVEL_SIZE = {0: 4.0, 1: 1.0, 2: 0.25}

spec = importlib.util.spec_from_file_location("buffer_poly", HERE / "buffer-poly.py")
buffer_poly = importlib.util.module_from_spec(spec)
spec.loader.exec_module(buffer_poly)


def tile_box(level, tile_id):
    size = LEVEL_SIZE[level]
    cols = int(round(360 / size))
    row, col = divmod(tile_id, cols)
    x, y = -180 + col * size, -90 + row * size
    return box(x, y, x + size, y + size)


def scan(tiles_dir):
    """Every tile in the directory: (relative path, level, size in bytes, its square)."""
    found = []
    for level in sorted(LEVEL_SIZE):
        root = tiles_dir / str(level)
        if not root.is_dir():
            continue
        for path in root.rglob("*.gph"):
            rel = path.relative_to(tiles_dir)
            tile_id = int("".join(rel.with_suffix("").parts[1:]))
            found.append((rel.as_posix(), level, path.stat().st_size, tile_box(level, tile_id)))
    found.sort()
    return found


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tiles", required=True, type=Path)
    p.add_argument("--profile", required=True, choices=["full", "drive"])
    p.add_argument("--graph-id", required=True)
    p.add_argument("--buffer-km", required=True, type=float)
    p.add_argument("--polys", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--osm-date", default="1970-01-01T00:00:00Z")
    p.add_argument("--keep", default=None, help="ids whose archives are kept (default: all)")
    p.add_argument("ids", nargs="+")
    args = p.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    keep = None if args.keep is None else set(args.keep.replace(",", " ").split())
    tiles = scan(args.tiles)
    if not tiles:
        sys.exit(f"{args.tiles}: no tiles")
    print(f"{args.tiles}: {len(tiles)} tiles, {sum(t[2] for t in tiles):,} bytes")
    tree = STRtree([t[3] for t in tiles])
    gz = ["pigz", "-n", "-9"] if shutil.which("pigz") else ["gzip", "-n", "-9"]
    suffix = "-valhalla.tar.gz" if args.profile == "full" else "-valhalla-drive.tar.gz"

    failed = False
    for sid in args.ids:
        poly = args.polys / f"{sid}.poly"
        with tempfile.TemporaryDirectory() as tmp:
            wide = Path(tmp) / "wide.poly"
            subprocess.run([sys.executable, str(HERE / "buffer-poly.py"), str(poly), str(args.buffer_km), str(wide)],
                           check=True, stdout=subprocess.DEVNULL)
            area = buffer_poly.read_poly(wide)
            # Split multipolygons so each part is checked on its own (Alaska's parts span the globe).
            parts = list(area.geoms) if hasattr(area, "geoms") else [area]
            picked = set()
            for part in parts:
                pp = prepared.prep(part)
                for i in tree.query(part):
                    if pp.intersects(tiles[i][3]):
                        picked.add(int(i))
            chosen = [tiles[i] for i in sorted(picked)]
            if not chosen:
                print(f"::error::{sid}: no tiles touch the state")
                failed = True
                continue
            # Directories first, then files, each sorted, so tar output is the same every time.
            dirs = sorted({str(Path(rel).parents[i]) for rel, *_ in chosen for i in range(len(Path(rel).parents) - 1)})
            listing = Path(tmp) / "list"
            listing.write_text("".join(f"./{d}\n" for d in dirs) + "".join(f"./{rel}\n" for rel, *_ in chosen))
            name = sid + suffix
            target = args.out / name
            with open(target, "wb") as f:
                tar = subprocess.Popen(
                    ["tar", "-C", str(args.tiles), "--no-recursion", "--owner=0", "--group=0", "--numeric-owner",
                     f"--mtime={args.osm_date}", "-cf", "-", "-T", str(listing)], stdout=subprocess.PIPE)
                subprocess.run(gz, stdin=tar.stdout, stdout=f, check=True)
                tar.stdout.close()
                if tar.wait() != 0:
                    sys.exit(f"{sid}: tar failed")
        h = hashlib.sha256()
        with open(target, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        levels = {}
        for _, level, _, _ in chosen:
            levels[str(level)] = levels.get(str(level), 0) + 1
        pack = {
            "id": sid,
            "profile": args.profile,
            "file": name,
            "graph_id": args.graph_id,
            "bytes": target.stat().st_size,
            "unpacked_bytes": sum(t[2] for t in chosen),
            "sha256": h.hexdigest(),
            "tiles": len(chosen),
            "tiles_by_level": levels,
        }
        (args.out / f"{sid}.{args.profile}.pack.json").write_text(json.dumps(pack, indent=2) + "\n")
        print(f"{sid} {args.profile}: {pack['bytes']:,} bytes ({pack['unpacked_bytes']:,} unpacked), "
              f"{pack['tiles']} tiles {levels}", flush=True)
        if keep is not None and sid not in keep:
            os.remove(target)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
