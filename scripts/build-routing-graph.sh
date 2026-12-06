#!/usr/bin/env bash
# Builds one Valhalla routing graph for a large area (the whole US), which each state's pack is then
# cut from (scripts/cut-routing-packs.py). Cutting every pack from one build is what makes packs of
# the same week combine: a tile that two packs share is the same file in both.
#   build-routing-graph.sh <work dir> <profile>
# Expects in <work dir>:
#   graph.osm.pbf       the whole area, made by merging the state extracts
#   timezones.sqlite    made by `valhalla_build_timezones`
#   admins.sqlite       optional: built here (and kept for the other profile) if missing
# Writes <work dir>/<profile>/ (the tile directory, only .gph files left) and <work dir>/<profile>.json
# (the Valhalla config the tiles were built with).
#   profile full:  everything Valhalla routes on (car, foot, bicycle)
#   profile drive: leaves out ways only usable on foot or by bicycle
# Elevation and transit are left out, as in the per-state packs.
#
# VALHALLA_LOCAL=1 runs the Valhalla tools from PATH instead of the pinned Docker image (for testing
# this script only).
set -euo pipefail
work="$1"
profile="$2"
here="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../routing/valhalla.env
. "$here/routing/valhalla.env"

case "$profile" in
  full) extra=() ;;
  drive) extra=(--mjolnir-include-pedestrian False --mjolnir-include-bicycle False) ;;
  *) echo "unknown profile $profile" >&2; exit 2 ;;
esac

work="$(cd "$work" && pwd)"
if [ -n "${VALHALLA_LOCAL:-}" ]; then
  dir="$work"
  v() { (cd "$dir" && "$@"); }
else
  dir=/data
  v() {
    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$work:/data" -w /data "$VALHALLA_IMAGE" "$@"
  }
fi

stamp() { date -u +%H:%M:%S; }

# config <name> <extra valhalla_build_config args...>: writes $work/<name>.json
config() {
  local name="$1"; shift
  v valhalla_build_config \
    --mjolnir-tile-dir "$dir/$name" \
    --mjolnir-tile-extract "" \
    --mjolnir-traffic-extract "" \
    --mjolnir-admin "$dir/admins.sqlite" \
    --mjolnir-timezone "$dir/timezones.sqlite" \
    --mjolnir-transit-dir "" \
    --mjolnir-concurrency "$(nproc)" \
    --additional-data-elevation "" \
    "$@" > "$work/$name.json"
}

if [ ! -s "$work/admins.sqlite" ]; then
  echo "::group::valhalla_build_admins (started $(stamp))"
  start=$SECONDS
  config admins
  v valhalla_build_admins -c "$dir/admins.json" "$dir/graph.osm.pbf"
  echo "admins: $((SECONDS - start)) s, $(stat -c %s "$work/admins.sqlite") bytes"
  echo "::endgroup::"
fi

echo "::group::$profile: valhalla_build_tiles (started $(stamp))"
start=$SECONDS
rm -rf "${work:?}/$profile"
config "$profile" "${extra[@]}"
v valhalla_build_tiles -c "$dir/$profile.json" "$dir/graph.osm.pbf"
echo "$profile tiles: $((SECONDS - start)) s"
echo "::endgroup::"

find "$work/$profile" -type f ! -name '*.gph' -print -delete
tiles="$(find "$work/$profile" -name '*.gph' | wc -l)"
bytes="$(find "$work/$profile" -name '*.gph' -printf '%s\n' | awk '{s += $1} END {print s + 0}')"
echo "$profile: $tiles tiles, $bytes bytes"
