#!/usr/bin/env bash
# Builds a search file from the made-up sample.osm and runs the weekly checks and a few known
# searches on it (checks.json). Needs osmium and python3 with places/requirements.txt.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
osmium cat -O "$here/sample.osm" -o "$work/sample.osm.pbf"
osmium tags-filter -O -o "$work/boundaries.osm.pbf" "$work/sample.osm.pbf" r/boundary=administrative
osmium tags-filter -O -o "$work/relations.osm.pbf" "$work/sample.osm.pbf" r/type=multipolygon r/type=boundary
# One TIGER segment: 1201-1299 on the left (odd), 1200-1298 on the right (even).
python3 - "$work/sample-addrfeat-2025.jsonl.gz" <<'PY'
import gzip, json, sys
row = {"tlid": 1, "name": "N Calispel St", "lf": 1201, "lt": 1299, "zl": "99201", "pl": "O",
       "rf": 1200, "rt": 1298, "zr": "99201", "pr": "E",
       "coords": [[-117.4155, 47.6680], [-117.4155, 47.6690]]}
# And a street OpenStreetMap doesn't have: it becomes a street row of its own.
hidden = {"tlid": 2, "name": "Hidden Ln", "rf": 2, "rt": 98, "pr": "E",
          "coords": [[-117.4300, 47.6800], [-117.4280, 47.6800]]}
# The next block of Hidden Ln, with a block missing between (as TIGER sometimes has).
hidden2 = {"tlid": 3, "name": "Hidden Ln", "rf": 200, "rt": 298, "pr": "E",
           "coords": [[-117.4260, 47.6800], [-117.4240, 47.6800]]}
with gzip.open(sys.argv[1], "wt") as f:
    f.write(json.dumps(row) + "\n")
    f.write(json.dumps(hidden) + "\n")
    f.write(json.dumps(hidden2) + "\n")
    # A rural mile with no points between its ends: the sampled range check must measure to the
    # line, not to its two vertices.
    f.write(json.dumps({"tlid": 4, "name": "158th Ave SE", "rf": 7400, "rt": 7498, "pr": "E",
                        "coords": [[-117.5000, 47.7000], [-117.5000, 47.7145]]}) + "\n")
PY
python3 "$root/scripts/build-places.py" --pbf "$work/sample.osm.pbf" --boundaries "$work/boundaries.osm.pbf" \
  --relations "$work/relations.osm.pbf" --area "$here/sample.poly" --tiger "$work/sample-addrfeat-2025.jsonl.gz" \
  --tiger-year 2025 --out "$work/sample.sqlite" --state sample --osm-date 2026-12-06T00:00:00Z \
  --built 2026-12-07T00:00:00Z --schema 1 --buffer-km 25
python3 "$root/scripts/check-places.py" "$work/sample.sqlite" --state sample --checks "$here/checks.json"
python3 - "$work/sample.sqlite" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
rows = dict(db.execute("SELECT a.number, a.city || ' / ' || c.name FROM addr a JOIN county c ON c.id = a.county"))
assert rows == {"1207": "Spokane / Spokane County", "5": "Outside Town / Spokane County"}, rows
print("cities and counties ok:", rows)
PY
