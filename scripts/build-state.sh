#!/usr/bin/env bash
# Builds and checks one state.
#   build-state.sh <id> "<neighbour ids>" "<lon,lat>"
# Expects:
#   data/extracts/<id>/<id>.osm.pbf and .poly for the state and each neighbour
#   data/sources/ with the water polygon, Natural Earth and lake files
#   build/planetiler.jar and profile/target/weekly-atlas-profile.jar
# Writes dist/<id>.pmtiles, dist/<id>.result.json and dist/<id>.verify.json, and exits non-zero if a check fails.
set -euo pipefail
id="$1"
neighbours="$2"
check_point="$3"
repo="${GITHUB_REPOSITORY:-McDunkinY/weekly-atlas}"

extracts=data/extracts
out="dist"
work="data/work/$id"
mkdir -p "$out" "$work"

# If a step fails, put the end of its output in the run's annotations, which show on the run page
# without opening the log.
mkdir -p data/logs
log="data/logs/$id.build.log"
exec > >(tee "$log") 2>&1
on_error() {
  local status=$? line=$1 command=$2
  {
    printf '::error title=%s failed (exit %s)::%s' "$id" "$status" "$command"
    tail -n 25 "$log" | grep -v '^::' | cut -c1-300 | sed 's/%/%25/g' | while IFS= read -r l; do printf '%%0A%s' "$l"; done
    printf '\n'
  } >&2
}
trap 'on_error $LINENO "$BASH_COMMAND"' ERR
cp_="build/planetiler.jar:profile/target/weekly-atlas-profile.jar"

inputs=("$extracts/$id/$id.osm.pbf")
for n in $neighbours; do
  inputs+=("$extracts/$n/$n.osm.pbf")
done

osm_date="$(osmium fileinfo -g header.option.osmosis_replication_timestamp "$extracts/$id/$id.osm.pbf")"
echo "$id: OSM data from $osm_date"

echo "::group::merge ${inputs[*]}"
osmium merge --overwrite -o "$work/all-versions.osm.pbf" "${inputs[@]}"
# Extracts from different dates (say, a newly added state next to stored ones) can hold two versions
# of an object on the border, and osmium merge keeps both, which breaks the build. Keep the newest.
osmium time-filter --overwrite -o "$work/merged.osm.pbf" "$work/all-versions.osm.pbf"
rm -f "$work/all-versions.osm.pbf"
ls -la "$work/merged.osm.pbf"
echo "::endgroup::"

# Leave a few GB of the runner's memory for the OS page cache, which Planetiler leans on.
mem_kb="$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
heap_mb=$(( mem_kb * 70 / 100 / 1024 ))

echo "::group::planetiler"
java "-Xmx${heap_mb}m" -cp "$cp_" io.github.mcdunkiny.weeklyatlas.Main build \
  --osm_path="$work/merged.osm.pbf" \
  --polygon="$extracts/$id/$id.poly" \
  --sources=data/sources \
  --output="$out/$id.pmtiles" \
  --tmpdir="$work/tmp" \
  --tileset_name="Weekly Atlas: $(python3 -c 'import json,sys; print(next(s["name"] for s in json.load(open("states/catalog.json"))["states"] if s["id"]==sys.argv[1]))' "$id")" \
  --maxzoom=14 \
  --force
echo "::endgroup::"
rm -rf "$work"

previous_bytes=0
if curl --fail --location --silent --retry 3 -o data/previous-index.json \
  "https://github.com/$repo/releases/latest/download/index.json"; then
  previous_bytes="$(python3 - "$id" <<'PY'
import json, sys
idx = json.load(open("data/previous-index.json"))
for s in idx.get("states", []):
    if s["id"] == sys.argv[1]:
        print(s["parts"]["map"]["bytes"])
        break
else:
    print(0)
PY
)"
fi
echo "$id: last week's size $previous_bytes bytes (0 means none)"

echo "::group::checks"
set +e
java -cp "$cp_" io.github.mcdunkiny.weeklyatlas.Main verify \
  --file="$out/$id.pmtiles" \
  --check_point="$check_point" \
  --previous_bytes="$previous_bytes" \
  --report="$out/$id.verify.json"
status=$?
set -e
echo "::endgroup::"

python3 - "$id" "$osm_date" "$out" <<'PY'
import hashlib, json, sys
from pathlib import Path
sid, osm_date, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
pm = out / f"{sid}.pmtiles"
h = hashlib.sha256()
with open(pm, "rb") as f:
    for chunk in iter(lambda: f.read(1 << 20), b""):
        h.update(chunk)
report = json.loads((out / f"{sid}.verify.json").read_text())
result = {
    "id": sid,
    "osm_date": osm_date,
    "file": pm.name,
    "bytes": pm.stat().st_size,
    "sha256": h.hexdigest(),
    "schema_version": report.get("schemaVersion"),
    "extras": report.get("extrasVersion"),
    "tiles": report.get("tiles"),
    "failures": report.get("failures", []),
}
(out / f"{sid}.result.json").write_text(json.dumps(result, indent=2))
print(json.dumps(result, indent=2))
PY

if [ "$status" -ne 0 ]; then
  echo "::error::$id failed its checks; last week's file will be carried forward"
  python3 -c 'import json,sys; [print("::error::" + f) for f in json.load(open(sys.argv[1]))["failures"]]' "$out/$id.result.json"
  exit 1
fi
echo "$id: all checks passed"
