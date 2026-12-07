#!/usr/bin/env bash
# Builds one profile of this week's routing packs: one Valhalla graph for every state at once, then
# each state's pack cut from it, so packs of the same week combine (a tile two packs share is the same
# file in both, and any set of them unpacks into one folder).
#   build-routing.sh <profile> "<state ids>"
#     profile full:  everything Valhalla routes on (car, foot, bicycle)
#     profile drive: leaves out ways only usable on foot or by bicycle
# Expects:
#   data/extracts/<id>/<id>.osm.pbf and .poly for every extract the build has (all of them go into
#   the graph; their .osm.pbf files are deleted once merged, to make room)
#   data/valhalla/timezones.sqlite, made by `valhalla_build_timezones`
#   Docker, pigz, osmium, and python3 with routing/requirements.txt installed
# Writes to dist/:
#   <id>-valhalla.tar.gz (full) or <id>-valhalla-drive.tar.gz (drive), for each state
#   <id>.<profile>.pack.json, for each state
#   routing-<profile>.json: the graph (graph_id, Valhalla version, dates, buffer), its packs and the
#     checks' failures, for assembling the release
# Exits non-zero if any check fails: the release then carries forward last week's packs of this
# profile, all of them together, so the published packs still come from one graph.
#
# VALHALLA_LOCAL=1 runs the Valhalla tools from PATH instead of the pinned Docker image (for testing
# this script; packs for release are only built with the image).
set -euo pipefail
profile="$1"
ids="$2"
here="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../routing/valhalla.env
. "$here/routing/valhalla.env"
built="${BUILT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
graph_id="${GRAPH_ID:-us-${built:0:10}}"
repo="${GITHUB_REPOSITORY:-McDunkinY/weekly-atlas}"
work="${ROUTING_WORK:-data/graph-$profile}"
out=dist
mkdir -p "$out" "$work"
rm -rf "${work:?}"/*

echo "::group::merge every extract into one file"
start=$SECONDS
mapfile -t inputs < <(find data/extracts -name '*.osm.pbf' | sort)
[ "${#inputs[@]}" -gt 0 ] || { echo "::error::no extracts in data/extracts"; exit 1; }
# The oldest extract's time is the time of the graph's data.
osm_date="$(for f in "${inputs[@]}"; do osmium fileinfo -g header.option.osmosis_replication_timestamp "$f" || true; done | grep . | sort | head -1 || true)"
# Neighbouring extracts overlap along their borders: merge keeps each object once, and time-filter
# keeps only the newest version where extracts of different dates disagree.
osmium merge "${inputs[@]}" -o - -f pbf | osmium time-filter -F pbf - -o "$work/graph.osm.pbf" -f pbf --overwrite
rm -f "${inputs[@]}"
echo "merged ${#inputs[@]} extracts in $((SECONDS - start)) s: $(stat -c %s "$work/graph.osm.pbf") bytes, OSM data from $osm_date"
echo "::endgroup::"
if [ -s data/valhalla/timezones.sqlite ]; then
  cp data/valhalla/timezones.sqlite "$work/"
elif [ -n "${VALHALLA_LOCAL:-}" ]; then
  echo "::warning::no time zone database (local test only)"
else
  echo "::error::data/valhalla/timezones.sqlite is missing"; exit 1
fi

"$here/scripts/build-routing-graph.sh" "$work" "$profile"
rm -f "$work/graph.osm.pbf"

failures="$work/failures.txt"
: > "$failures"
previous=""
if curl --fail --location --silent --retry 3 -o "$work/previous-index.json" \
  "https://github.com/$repo/releases/latest/download/index.json"; then
  previous="$work/previous-index.json"
fi

echo "::group::$profile: route at each state's check point"
python3 "$here/scripts/check-routing.py" points --tiles "$work/$profile" --config "$work/$profile.json" \
  --profile "$profile" --failures "$failures" $ids || true
echo "::endgroup::"

echo "::group::$profile: cut each state's pack"
start=$SECONDS
mkdir -p "$work/polys"
for id in $ids; do cp "data/extracts/$id/$id.poly" "$work/polys/"; done
python3 "$here/scripts/cut-routing-packs.py" --tiles "$work/$profile" --profile "$profile" --graph-id "$graph_id" \
  --buffer-km "$ROUTING_BUFFER_KM" --polys "$work/polys" --out "$out" --osm-date "$osm_date" $ids ||
  echo "some packs couldn't be cut" >> "$failures"
echo "cut in $((SECONDS - start)) s"
rm -rf "${work:?}/$profile"
echo "::endgroup::"

echo "::group::$profile: packs combine"
python3 "$here/scripts/check-routing.py" packs --packs "$out" --config "$work/$profile.json" --profile "$profile" \
  --checks "$here/routing/combine-checks.txt" --failures "$failures" ${previous:+--previous "$previous"} $ids || true
echo "::endgroup::"

python3 - "$profile" "$graph_id" "$VALHALLA_VERSION" "$built" "$osm_date" "$ROUTING_BUFFER_KM" "$out" "$failures" $ids <<'PY'
import json, sys
from pathlib import Path
profile, graph_id, version, built, osm_date, buffer_km, out, failures, *ids = sys.argv[1:]
out = Path(out)
packs = []
for sid in ids:
    f = out / f"{sid}.{profile}.pack.json"
    if f.exists():
        packs.append(json.loads(f.read_text()))
result = {
    "profile": profile,
    "graph_id": graph_id,
    "valhalla": version,
    "built": built,
    "osm_date": osm_date,
    "buffer_km": float(buffer_km) if "." in buffer_km else int(buffer_km),
    "failures": [l.strip() for l in open(failures) if l.strip()],
    "packs": packs,
}
missing = [sid for sid in ids if sid not in {p["id"] for p in packs}]
if missing:
    result["failures"].append(f"no pack for {', '.join(missing)}")
(out / f"routing-{profile}.json").write_text(json.dumps(result, indent=2) + "\n")
total = sum(p["bytes"] for p in packs)
print(f"{profile}: {len(packs)} packs, {total:,} bytes, graph {graph_id}")
for f in result["failures"]:
    print(f"::error::{profile}: {f}")
sys.exit(1 if result["failures"] else 0)
PY
