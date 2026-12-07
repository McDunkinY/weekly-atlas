#!/usr/bin/env bash
# Builds and checks one state's offline search file.
#   build-places.sh <id> "<neighbour ids>"
# Expects:
#   data/extracts/<id>/<id>.osm.pbf and .poly, and each neighbour's .osm.pbf (the same files the map
#   is built from)
#   data/tiger/<id>-addrfeat-<year>.jsonl.gz for the state and each neighbour, from fetch-tiger.py
#   (missing files are a warning: the file is built without those address ranges, and the
#   interpolation check decides whether it can be published)
#   osmium, pigz (or gzip), and python3 with places/requirements.txt installed
# Writes to dist/:
#   <id>-places.sqlite.gz  the search file
#   <id>.places.json       for assembling the release, with the check failures
# Exits non-zero if any check fails.
set -euo pipefail
id="$1"
neighbours="$2"
repo="${GITHUB_REPOSITORY:-McDunkinY/weekly-atlas}"
built="${BUILT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
here="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=../places/places.env
. "$here/places/places.env"

extracts=data/extracts
out=dist
work="data/places/$id"
rm -rf "$work"
mkdir -p "$out" "$work"
file="$id-places.sqlite.gz"

osm_date="$(osmium fileinfo -g header.option.osmosis_replication_timestamp "$extracts/$id/$id.osm.pbf")"
echo "$id: OSM data from $osm_date"

echo "::group::cut the state plus $PLACES_BUFFER_KM km"
python3 "$here/scripts/buffer-poly.py" "$extracts/$id/$id.poly" "$PLACES_BUFFER_KM" "$work/area.poly"
inputs=("$extracts/$id/$id.osm.pbf")
for n in $neighbours; do
  if [ -s "$extracts/$n/$n.osm.pbf" ]; then
    inputs+=("$extracts/$n/$n.osm.pbf")
  else
    echo "::error::$id: the extract for neighbour $n is missing"
    exit 1
  fi
done
# Only what search needs, before merging: addresses, named things (streets too) and boundaries (with the nodes
# and ways they're made of).
i=0
filtered=()
for f in "${inputs[@]}"; do
  i=$((i + 1))
  osmium tags-filter --overwrite -o "$work/in-$i.osm.pbf" "$f" \
    nwr/addr:housenumber nwr/name r/boundary=administrative
  filtered+=("$work/in-$i.osm.pbf")
done
# Extracts of different dates can hold two versions of the same border object; keep only the newest.
osmium merge --overwrite -o "$work/all-versions.osm.pbf" "${filtered[@]}"
rm -f "${filtered[@]}"
osmium time-filter --overwrite -o "$work/merged.osm.pbf" "$work/all-versions.osm.pbf"
rm -f "$work/all-versions.osm.pbf"
# "smart" keeps boundaries and multipolygons whole where they cross the cut, so cities and parks at
# the edge stay valid areas.
osmium extract --overwrite --strategy=smart -S types=multipolygon,boundary --polygon="$work/area.poly" \
  -o "$work/search.osm.pbf" "$work/merged.osm.pbf"
rm -f "$work/merged.osm.pbf"
osmium tags-filter --overwrite -o "$work/boundaries.osm.pbf" "$work/search.osm.pbf" r/boundary=administrative
osmium tags-filter --overwrite -o "$work/relations.osm.pbf" "$work/search.osm.pbf" \
  r/type=multipolygon r/type=boundary
ls -la "$work"
echo "::endgroup::"

echo "::group::TIGER/Line address ranges"
tiger=()
tiger_year=""
for n in "$id" $neighbours; do
  f="$(ls data/tiger/"$n"-addrfeat-*.jsonl.gz 2>/dev/null | sort | tail -n 1 || true)"
  if [ -n "$f" ]; then
    tiger+=("$f")
    y="${f##*-addrfeat-}"; y="${y%%.*}"
    if [ -z "$tiger_year" ] || [ "$y" -lt "$tiger_year" ]; then tiger_year="$y"; fi
  else
    echo "::warning::$id: no TIGER/Line address ranges for $n; building without them"
  fi
done
printf '%s\n' "${tiger[@]}"
echo "::endgroup::"

echo "::group::build"
python3 "$here/scripts/build-places.py" --pbf "$work/search.osm.pbf" --boundaries "$work/boundaries.osm.pbf" \
  --relations "$work/relations.osm.pbf" --area "$work/area.poly" --tiger "${tiger[@]}" \
  --tiger-year "$tiger_year" --out "$work/$id-places.sqlite" --state "$id" --osm-date "$osm_date" \
  --built "$built" --schema "$PLACES_SCHEMA" --buffer-km "$PLACES_BUFFER_KM" | tee "$work/counts.json"
rm -f "$work"/*.osm.pbf
echo "::endgroup::"

if command -v pigz >/dev/null; then gz=(pigz -n -9); else gz=(gzip -n -9); fi
unpacked="$(stat -c %s "$work/$id-places.sqlite")"
"${gz[@]}" -c "$work/$id-places.sqlite" > "$out/$file"
bytes="$(stat -c %s "$out/$file")"
echo "$id: $file, $bytes bytes ($unpacked unpacked)"

previous_bytes=0
if curl --fail --location --silent --retry 3 -o data/previous-index.json \
  "https://github.com/$repo/releases/latest/download/index.json"; then
  previous_bytes="$(python3 - "$id" <<'PY'
import json, sys
idx = json.load(open("data/previous-index.json"))
for s in idx.get("states", []):
    if s["id"] == sys.argv[1]:
        print((s.get("parts", {}).get("places") or {}).get("bytes", 0))
        sys.exit()
print(0)
PY
)"
fi

echo "::group::checks"
status=0
python3 "$here/scripts/check-places.py" "$work/$id-places.sqlite" --state "$id" \
  --checks "$here/states/places-checks.json" --bytes "$bytes" --previous-bytes "$previous_bytes" \
  --report "$work/checks.json" || status=1
echo "::endgroup::"

python3 - "$out/$file" "$unpacked" "$osm_date" "$tiger_year" "$built" "$PLACES_SCHEMA" "$PLACES_BUFFER_KM" \
  "$work/counts.json" "$work/checks.json" "$out/$id.places.json" <<'PY'
import hashlib, json, sys
from pathlib import Path
path, unpacked, osm_date, tiger_year, built, schema, buffer_km, counts, checks, result = sys.argv[1:]
h = hashlib.sha256()
with open(path, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
checks = json.loads(Path(checks).read_text())
r = {
    "file": Path(path).name,
    "bytes": Path(path).stat().st_size,
    "unpacked_bytes": int(unpacked),
    "sha256": h.hexdigest(),
    "schema": int(schema),
    "osm_date": osm_date,
    "tiger_year": int(tiger_year) if tiger_year else None,
    "built": built,
    "buffer_km": int(buffer_km),
    "rows": json.loads(Path(counts).read_text()),
    "checks": checks["checks"],
    "failures": checks["failures"],
}
Path(result).write_text(json.dumps(r, indent=2, ensure_ascii=False))
print(json.dumps(r, indent=2, ensure_ascii=False))
PY

if [ "$status" -ne 0 ]; then
  echo "::error::$id: $file failed its checks; last week's will be carried forward if it has the same schema"
  exit 1
fi
rm -rf "$work"
echo "$id: the search file passed its checks"
