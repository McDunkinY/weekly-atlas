# Weekly Atlas

Free, ready-to-use offline map files for US states, rebuilt every week from
[OpenStreetMap](https://www.openstreetmap.org/) and hosted on GitHub Releases.

Download a state and draw a full street map with no server, no account and no API key. Each state is
one [PMTiles](https://github.com/protomaps/PMTiles) file of vector tiles in the
[OpenMapTiles](https://openmaptiles.org/schema/) schema, so MapLibre and stock OpenMapTiles styles
work on it unchanged.

Every state also gets offline **routing packs**: the state's road network as
[Valhalla](https://github.com/valhalla/valhalla) routing tiles, for turn-by-turn directions on the
device. See [Routing packs](#routing-packs).

> **Independent project.** OpenStreetMap is a trademark of the OpenStreetMap Foundation. This project
> is not endorsed by or affiliated with the OpenStreetMap Foundation, nor with OpenMapTiles, MapTiler,
> Geofabrik or GitHub. The maps come with **no warranty** and must not be relied on for safety:
> see [Legal](#legal).

## States

| State | File | Size | OpenStreetMap data from |
| --- | --- | --- | --- |
<!-- states-table -->
| Washington | `washington.pmtiles` | 315 MB (330,298,238 bytes) | 2026-11-29 21:21 UTC |
| Idaho | `idaho.pmtiles` | 134 MB (140,025,462 bytes) | 2026-11-29 21:21 UTC |
| Oregon | `oregon.pmtiles` | 229 MB (239,800,325 bytes) | 2026-11-29 21:21 UTC |
<!-- /states-table -->

This table shows the first complete build (release `2026-12-01`), about 684 MB for all three states. Each week's sizes and dates are in that week's
[release notes](https://github.com/McDunkinY/weekly-atlas/releases/latest) and in
[`index.json`](https://github.com/McDunkinY/weekly-atlas/releases/latest/download/index.json).

From the next weekly build, every state is built: all 50 states, the District of Columbia and Puerto
Rico, 52 files and about 10 GB a week. Their sizes will be added here once that release is out.

## Download

Every week's release holds:

| File | What it is |
| --- | --- |
| `index.json` | Every state in the release: file names, sizes, checksums, data date, bounds. Apps read this first. |
| `<state>.pmtiles` | The whole state as vector tiles, zoom 0 to 14. |
| `<state>-valhalla.tar.gz` | The state's Valhalla routing tiles, full (driving, walking, cycling). See [Routing packs](#routing-packs). |
| `<state>-valhalla-drive.tar.gz` | The same, driving only, and smaller. |
| `<state>-valhalla.json` | The state's routing manifest: both packs, with Valhalla version, dates and sizes. |
| `states.geojson` | A simplified outline of each state, to tell which state a point is in. |
| `SHA256SUMS` | Checksums of every file, for downloading by hand. |

Stable addresses that always point at the newest release:

```
https://github.com/McDunkinY/weekly-atlas/releases/latest/download/index.json
https://github.com/McDunkinY/weekly-atlas/releases/latest/download/washington.pmtiles
```

A fixed week, which never changes while that release is kept:

```
https://github.com/McDunkinY/weekly-atlas/releases/download/2026-12-07/washington.pmtiles
```

State file names are the lower-case, hyphenated state name, as Geofabrik names them: `washington`,
`new-york`, `district-of-columbia`, `puerto-rico`. A name never changes once published.

Releases are tagged with their build date (`2026-12-07`). A new one is built every Sunday at 06:00
UTC, and the last 2 are kept (with every state, a release is about 11 GB of maps plus the routing
packs, see [Large states](#large-states)).

## Using a file

**Download it whole.** A plain HTTPS GET of the address above. Check the file against `sha256` in
`index.json` (or `SHA256SUMS`).

```sh
curl -LO https://github.com/McDunkinY/weekly-atlas/releases/latest/download/washington.pmtiles
```

**Stream it.** PMTiles readers fetch only the tiles they need with HTTP Range requests. GitHub
answers a release download with redirects to its file storage, which takes Range requests. Follow
the redirects once and reuse the address it gives for a few minutes; it expires, so fetch the
redirect again when it does.

```sh
# Follow the redirects once and keep the final address (it expires after a while).
url=$(curl -sL -r 0-0 -o /dev/null -w '%{url_effective}' \
  https://github.com/McDunkinY/weekly-atlas/releases/latest/download/washington.pmtiles)
curl -s -r 0-126 "$url" | head -c 7   # "PMTiles", from the 127-byte header
```

**Draw it.** Any PMTiles-aware client works, for example MapLibre with the
[pmtiles](https://www.npmjs.com/package/pmtiles) protocol, or the
[PMTiles viewer](https://pmtiles.io/) with a downloaded file. Point a stock OpenMapTiles style (such
as [OSM Bright](https://github.com/openmaptiles/osm-bright-gl-style) or
[Positron](https://github.com/openmaptiles/positron-gl-style)) at it as its `openmaptiles` source.

**Resume a download.** Release files take HTTP Range requests, so an interrupted download can carry
on where it stopped (`curl -C -`, or a `Range: bytes=<have>-` header on the redirected address).

**Stay up to date.** Compare `osm_date` or `sha256` in the latest `index.json` with what you have.

## Routing packs

Each state in [`states/routing.txt`](states/routing.txt) (every state in the weekly build) gets two
[Valhalla](https://github.com/valhalla/valhalla) routing packs, for routing on the device with no
server:

| File | What it is |
| --- | --- |
| `<state>-valhalla.tar.gz` | **Full**: everything Valhalla routes on, for driving, walking and cycling directions. |
| `<state>-valhalla-drive.tar.gz` | **Driving only**: leaves out ways that only pedestrians or cyclists may use (footways, paths, cycleways, steps, pedestrian streets) and keeps everything a car can use. Smaller. |
| `<state>-valhalla.json` | The state's manifest: both packs as listed in `index.json`. |

```
https://github.com/McDunkinY/weekly-atlas/releases/latest/download/washington-valhalla.tar.gz
https://github.com/McDunkinY/weekly-atlas/releases/latest/download/washington-valhalla-drive.tar.gz
```

**Valhalla version.** The packs are built with one fixed Valhalla release, pinned in
[`routing/valhalla.env`](routing/valhalla.env) (now **3.9.3**, from the official Docker image pinned by
digest). An app must route with the same Valhalla version: other versions may not read the tiles.
The version changes only on purpose, in its own change to this repository, and the first release built
with a new version says so at the top of its notes. A pack is never carried forward across a version
change. `valhalla` in `index.json` gives the version of each pack.

**Using one.** Each archive is a gzip-compressed tar of a Valhalla tile directory, exactly as
`valhalla_build_tiles` lays it out (`0/`, `1/`, `2/`, then `*.gph` tiles). Download it (resuming if
interrupted, see above), check `sha256`, unpack it into an empty folder and point
`mjolnir.tile_dir` in the Valhalla config at that folder:

```sh
mkdir -p tiles && tar -xzf washington-valhalla-drive.tar.gz -C tiles
```

```json
{ "mjolnir": { "tile_dir": "/path/to/tiles", "tile_extract": "" } }
```

`unpacked_bytes` in `index.json` is the space the tiles take once unpacked.

**What's in it.** Valhalla's road, path and ferry data with its time zones and administrative areas,
built with `valhalla_build_config`, `valhalla_build_admins`, `valhalla_build_timezones` and
`valhalla_build_tiles`. No elevation and no transit for now.

**Borders.** A pack holds every routing tile that touches its state's outline widened by 25 km, so a
route near the state line or a little across it works from one pack. Tiles are squares of 0.25° (about
28 km) for local roads, 1° for main roads and 4° for highways, so a pack reaches somewhat past 25 km.
Along the Canadian and Mexican borders, packs hold only the narrow strip past the border that the US
extracts include, so routes into Canada or Mexico won't work.

**Combining packs.** Every week, all packs of a profile are cut from one Valhalla graph of the whole
US, named by `graph_id` in `index.json` (for example `us-2026-12-13`). Packs with the same `graph_id`
and profile hold the same bytes for every tile they share, so any of them can be unpacked into one
folder, one over the other, and routes run across them: download Washington's and Oregon's packs to
route from Seattle to Salem. Don't mix packs of different `graph_id`s in one folder: tile numbers are
reused between builds, so mixed tiles break routing. Packs from before `graph_id` was added
(the 2026-12-06 release) were built state by state and don't combine.

**Checks.** Each week, before any pack is published: on the whole graph, a driving route must be found
at a city centre in every state (with the full graph, also a walking and a cycling route). Then every
two neighbouring states' packs must hold identical bytes (SHA-256) for every tile they share; the packs
listed in [`routing/combine-checks.txt`](routing/combine-checks.txt) are unpacked together into one
folder and must route across the state lines (Seattle to Salem, Seattle to Boise, Spokane to Sandpoint
and others); and no pack may be more than 30% smaller than last week's. If any check fails, none of that
week's packs of that profile are published: last week's are carried forward for every state, all
together so they still come from one build, if they have the same Valhalla version.

Directions built from these packs must credit OpenStreetMap (see [Attribution](#attribution)).

## Attribution

The data is © OpenStreetMap contributors, under the
[Open Database Licence](https://www.openstreetmap.org/copyright). The tiles follow the OpenMapTiles
schema, which asks for credit too.

**Anyone showing a map made from these files must show this credit, with its links:**

> [© OpenMapTiles](https://openmaptiles.org/) [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright)

The same text is in every `index.json` (`attribution`), in every release's notes and in every
file's metadata. See [DATA-LICENSE.md](DATA-LICENSE.md) for the data licence.

### Credits

Weekly Atlas is built from other people's open work:

| What | Used for | Licence |
| --- | --- | --- |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors | All map data | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) |
| [OpenMapTiles](https://openmaptiles.org/) schema | Layer and attribute design of the tiles | [CC-BY 4.0](https://github.com/openmaptiles/openmaptiles/blob/master/LICENSE.md) (credit required, as above) |
| [Geofabrik](https://download.geofabrik.de/) | Each state's `.poly` outline, and its first extract when only a few states are added | ODbL (OpenStreetMap data) |
| [OpenStreetMap planet file](https://registry.opendata.aws/osm/) on AWS Open Data | Each state's first extract when many are added at once | ODbL (OpenStreetMap data) |
| [OpenStreetMap replication feed](https://planet.openstreetmap.org/replication/) | Weekly updates to the extracts | ODbL (OpenStreetMap data) |
| [OSM water polygons](https://osmdata.openstreetmap.de/data/water-polygons.html), osmdata.openstreetmap.de | Oceans and coastline | ODbL (OpenStreetMap data) |
| [Natural Earth](https://www.naturalearthdata.com/) | Low-zoom land, lakes and boundaries | Public domain |
| OpenMapTiles lake centerlines | Lake label placement | Derived from OpenStreetMap data |
| [timezone-boundary-builder](https://github.com/evansiroky/timezone-boundary-builder) | Time zones in the routing packs | [ODbL 1.0](https://github.com/evansiroky/timezone-boundary-builder/blob/master/LICENSE) (derived from OpenStreetMap data) |
| [Valhalla](https://github.com/valhalla/valhalla) | Building the routing packs (official Docker image) | [MIT](https://github.com/valhalla/valhalla/blob/master/COPYING) |
| [Planetiler](https://github.com/onthegomap/planetiler) and its [OpenMapTiles profile](https://github.com/openmaptiles/planetiler-openmaptiles) | Building the tiles | Apache 2.0 and BSD-3-Clause |
| [Osmium](https://osmcode.org/osmium-tool/) | Updating, cutting and merging extracts | GPL 3.0 (run as a tool, not distributed) |
| [PMTiles](https://github.com/protomaps/PMTiles) by Protomaps | File format | BSD-3-Clause |

Planetiler, Osmium and Valhalla are downloaded at build time and are not part of this repository or
its releases. The routing packs hold data built by Valhalla, not Valhalla itself; an app that routes on
them ships its own Valhalla, under Valhalla's MIT licence.

## File format

Each state file is a [PMTiles v3](https://github.com/protomaps/PMTiles/blob/main/spec/v3/spec.md)
archive of gzip-compressed Mapbox Vector Tiles, zoom 0 to 14, in the OpenMapTiles schema as
[Planetiler](https://github.com/onthegomap/planetiler)'s OpenMapTiles profile writes it. All
standard layers are there: `transportation`, `transportation_name`, `building` (with heights),
`water`, `waterway`, `landcover`, `landuse`, `park`, `poi`, `place`, `housenumber`, `boundary`,
`aeroway`, `aerodrome_label`, `mountain_peak` and `water_name`.

**Border tiles are complete.** Each state is built from its own extract merged with its neighbours',
and only the tiles that touch the state's outline are kept. So a tile on a state line holds the roads
and buildings on both sides, and two neighbouring files show the same roads, buildings, addresses,
points of interest and extra-layer features in their shared border tiles at street zooms; an app can
use whichever file it has. Labels and merged shapes on a shared tile can differ slightly between the
two files, for example the list of routes on a highway that runs on into other states. At low zooms,
where one tile spans several states, a tile also reaches states beyond the neighbours and shows only
what's in the merged extracts. The outline is Geofabrik's, which runs a little past the state line,
so the outlines of neighbouring states overlap slightly. A point in the overlap is in both files.

Along the Canadian and Mexican borders, a file holds only what Geofabrik's US extracts include, which
is a narrow strip past the border.

### Extra layers

These carry data the OpenMapTiles schema leaves out. They are in zoom 14 tiles only. An attribute
that isn't tagged in OpenStreetMap is left out of the feature.

#### `parking_area` (polygons)

Parking lots and garages: OpenStreetMap areas tagged `amenity=parking`.

| Attribute | Type | Meaning |
| --- | --- | --- |
| `osm_id` | number | OpenStreetMap way or relation id |
| `parking` | string | The `parking` tag: `surface`, `multi-storey`, `underground`, `rooftop`, `street_side`, … |
| `name` | string | Name |
| `access` | string | The `access` tag: `yes`, `customers`, `private`, … |
| `fee` | string | The `fee` tag: `yes`, `no`, … |
| `capacity` | number | Number of spaces, when tagged as a whole number |
| `levels` | number | Number of levels, from `parking:levels` or else `building:levels` |

#### `parking_entrance` (points)

Entrances to garages: nodes tagged `amenity=parking_entrance`.

| Attribute | Type | Meaning |
| --- | --- | --- |
| `osm_id` | number | OpenStreetMap node id |
| `parking` | string | The `parking` tag, usually `underground` or `multi-storey` |
| `access` | string | The `access` tag |
| `level` | string | The `level` tag as written, e.g. `-1` |

#### `road_feature` (points)

Traffic signals, stop and give-way signs, and railway crossings.

| Attribute | Type | Meaning |
| --- | --- | --- |
| `osm_id` | number | OpenStreetMap node id |
| `class` | string | `traffic_signals` (`highway=traffic_signals`), `stop` (`highway=stop`), `give_way` (`highway=give_way`), or `rail_crossing` (`railway=level_crossing` or `railway=crossing`) |
| `direction` | string | `forward`, `backward` or `both`, relative to the way the sign is on, when tagged (`direction`, or `traffic_signals:direction`, `stop:direction`, `give_way:direction`) |
| `all_way` | boolean | On `stop` only: `true` for an all-way stop (`stop=all`), otherwise `false` |

A node tagged as two things (say a stop sign at a level crossing) gives one point for each.

#### `speed_limit` (lines)

Roads (`highway=*`) with a `maxspeed`, `maxspeed:forward` or `maxspeed:backward` tag.

| Attribute | Type | Meaning |
| --- | --- | --- |
| `osm_id` | number | OpenStreetMap way id |
| `highway` | string | The `highway` tag: `motorway`, `primary`, `residential`, … |
| `maxspeed` | string | The `maxspeed` tag as written, e.g. `35 mph`, `none`, `signals` |
| `maxspeed_kmh` | number | `maxspeed` in km/h. `35 mph` is converted (56.3). Left out for values that aren't a speed, such as `none` or `signals` |
| `maxspeed_forward_kmh` | number | `maxspeed:forward` in km/h |
| `maxspeed_backward_kmh` | number | `maxspeed:backward` in km/h |
| `oneway` | number | `1` if traffic only goes the way the line is drawn, `-1` if only against it, left out if both ways. Roundabouts and motorways count as one-way unless tagged `oneway=no` |

Speeds in km/h are always numbers: whole numbers when exact, otherwise rounded to one decimal place.

### Versions

`schema` in `index.json` gives the OpenMapTiles schema version (for example `openmaptiles-3.16`) and
`extras` the version of the extra layers above (now `1`). Any change to the extra layers' names or
attributes raises `extras` and is noted here.

## index.json

```json
{
  "format": 1,
  "built": "2026-12-07T06:00:00Z",
  "attribution": "© OpenMapTiles © OpenStreetMap contributors",
  "states": [
    {
      "id": "washington",
      "name": "Washington",
      "iso": "US-WA",
      "osm_date": "2026-12-06T20:21:02Z",
      "bounds": [-124.85, 45.54, -116.91, 49.0],
      "parts": {
        "map": {
          "file": "washington.pmtiles",
          "bytes": 201326592,
          "sha256": "…",
          "schema": "openmaptiles-3.16",
          "extras": 1,
          "minzoom": 0,
          "maxzoom": 14
        },
        "routing": [
          {
            "profile": "full",
            "file": "washington-valhalla.tar.gz",
            "bytes": 290000000,
            "unpacked_bytes": 698000000,
            "sha256": "…",
            "format": "valhalla-tiles-tar-gz",
            "valhalla": "3.9.3",
            "graph_id": "us-2026-12-07",
            "built": "2026-12-07T06:00:00Z",
            "osm_date": "2026-12-06T20:21:02Z",
            "tiles": 679,
            "buffer_km": 25
          },
          {
            "profile": "drive",
            "file": "washington-valhalla-drive.tar.gz",
            "…": "the same fields"
          }
        ]
      }
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `format` | Changes only for a breaking change to this file. |
| `built` | When the release was built (UTC). |
| `attribution` | The credit anyone showing the map must show. |
| `states[].id` | The state's file name stem. Never changes. |
| `states[].iso` | ISO 3166-2 code. |
| `states[].osm_date` | Time of the OpenStreetMap data in the file. |
| `states[].bounds` | `[west, south, east, north]` of the state's outline, in degrees. |
| `states[].carried_forward` | `true` when this week's build of the state failed its checks and last week's file was kept. Its `osm_date` is then a week older. |
| `states[].parts` | The downloadable parts of the state: `map`, and `routing` for states with a routing pack. |
| `parts.map.file`, `bytes`, `sha256` | The file in this release, its size and checksum. |
| `parts.map.schema`, `extras` | Format versions, see above. |
| `parts.map.minzoom`, `maxzoom` | Zoom range. |
| `parts.routing[]` | The state's routing packs, one per profile. |
| `parts.routing[].profile` | `full` (driving, walking, cycling) or `drive` (driving only). |
| `parts.routing[].file`, `bytes`, `sha256` | The `.tar.gz` in this release, its download size and checksum. |
| `parts.routing[].unpacked_bytes` | Size of the tiles once unpacked. |
| `parts.routing[].format`, `valhalla` | `valhalla-tiles-tar-gz`, and the Valhalla version the pack needs. |
| `parts.routing[].graph_id` | The graph the pack was cut from, like `us-2026-12-13`. Packs with the same `graph_id` and profile combine in one folder. |
| `parts.routing[].built`, `osm_date` | When the pack was built, and the time of its OpenStreetMap data. |
| `parts.routing[].tiles`, `buffer_km` | Number of tiles, and how far past the state line the pack reaches. |
| `parts.routing[].carried_forward` | `true` when this week's packs of this profile failed their checks and last week's were kept, for every state. |

Each state's map is published or carried forward on its own, and each profile's set of routing packs as
a whole: a state can have a fresh map and last week's routing packs. A state without routing packs has
no `routing`.

Adding fields or parts is not a breaking change; apps should ignore what they don't know. A later part
is planned for address search (`places`), so apps that only draw maps won't notice it.

## Known limits

- GitHub gives no uptime promise for release files.
- Web pages may not be able to stream a file straight from GitHub in the browser, because release
  downloads may not allow cross-site requests. Native apps and servers are unaffected.
- If use grows heavy, the files may also be mirrored elsewhere later. The addresses in `index.json`
  stay the contract.

## How it's built

A [GitHub Actions workflow](.github/workflows/weekly.yml) runs every Sunday at 06:00 UTC, one job per
state:

1. **Update** each state's OpenStreetMap extract, and its neighbours'. The extracts are kept in the
   [`osm-data`](https://github.com/McDunkinY/weekly-atlas/releases/tag/osm-data) release. Each week
   they are brought up to date with that week's changes from OpenStreetMap's
   [replication feed](https://planet.openstreetmap.org/replication/day/), downloaded once for all
   states, and cut back to the state's outline with [Osmium](https://osmcode.org/osmium-tool/). A
   state's extract and `.poly` outline come from [Geofabrik](https://download.geofabrik.de/north-america/us.html)
   only once, when the state is added. When many states are added at once, the weekly
   [planet file](https://registry.opendata.aws/osm/) is instead streamed once from AWS Open Data and
   cut to each state's Geofabrik outline, since Geofabrik turns away GitHub's runners after a few
   downloads. A stored extract can be cut again the same way with the workflow's *Reseed* input
   (state ids, with *Store data* ticked). `osm-data` holds the build's inputs, not maps.
2. **Merge** the state with its neighbours (`osmium merge`).
3. **Build** with a pinned, checksum-checked [Planetiler](https://github.com/onthegomap/planetiler)
   release, using the [profile](profile/) in this repository: the OpenMapTiles profile plus the extra
   layers. Output is limited to tiles that touch the state's outline. Planetiler's other inputs
   (water polygons, Natural Earth, lake centerlines) are cached for a month.
4. **Check** that the file opens, every tile decodes, every layer is present, a city centre in the
   state has roads, buildings and a `road_feature`, and the size is within 30% of last week's.
   A state that fails is not published; last week's file is carried forward instead.
   Neighbouring states are also compared: every tile at zoom 12 to 14 that is in both files must show
   the same roads, buildings, addresses, points of interest and extra-layer features. A mismatch is
   flagged on the workflow run but doesn't stop the release.
5. **Route.** Merge every state's extract into one file of the whole US and run the pinned Valhalla
   Docker image on it (`valhalla_build_config`, `valhalla_build_admins`, `valhalla_build_tiles`, with
   the time zone database `valhalla_build_timezones` made once per Valhalla version), once for the
   full graph and once for the driving-only graph, in two jobs side by side. Then cut each state in
   [`states/routing.txt`](states/routing.txt) from the graph: every tile that touches the state's
   outline widened by 25 km, as a `.tar.gz`. Check them as described in
   [Routing packs](#routing-packs).
6. **Publish** one release for the week with `index.json`, `states.geojson`, `SHA256SUMS`, the state
   files and the routing packs, and delete releases older than the last 2.

The states that are built are listed one per line in [`states/build.txt`](states/build.txt). Every
state's neighbours and check point are in [`states/catalog.json`](states/catalog.json).

### Large states

A standard runner has 4 CPUs, 16 GB of memory, about 120 GB of free disk once the workflow clears
unused tools (measured 2026-12-06) and 6 hours per job. Every state fits. In the first all-states dry run
(2026-12-02) the slowest build was California at 20 minutes (an 800 MB file); Florida (640 MB) and
Texas (610 MB) took 14 and 13 minutes. Alaska is 460 MB despite its small extract: at its latitude
the map needs many more tiles for the same area. All 52 files came to about 10.9 GB.

The routing packs more than double that. In the first dry run cutting every pack from one US graph
(2026-12-06), the full packs came to about 12.5 GB and the driving-only packs to about 9.8 GB, so a
release is about 33 GB. The largest files are California (full 695 MB, driving only 506 MB) and Texas
(652 MB and 550 MB), well inside GitHub's 2 GB limit per file. Each US graph took about 1 hour 40
minutes to build and each routing job about 3 hours, with about 7 GB of memory and 95 GB of disk at
the peak, inside a standard runner's limits. GitHub doesn't limit a release's total size; 2 weekly releases are kept.

If a state ever outgrows a standard runner, set `"runner"` for it in `catalog.json` to a larger one,
after checking with a dry run (*Publish* unticked, the state's id in *Try states*).

### Building locally

You need Java 21 and osmium-tool, and for routing packs Docker and Python 3 with
[`routing/requirements.txt`](routing/requirements.txt).

```sh
scripts/fetch-planetiler.sh                # pinned Planetiler jar into build/
mvn -f profile/pom.xml package             # builds the profile and runs its tests
```

## Legal

**Trademarks.** OpenStreetMap is a trademark of the OpenStreetMap Foundation. This project uses
OpenStreetMap data but is not endorsed by or affiliated with the OpenStreetMap Foundation.
OpenMapTiles is a trademark of MapTiler AG, and GitHub is a trademark of GitHub, Inc. Neither is
affiliated with this project. Names are used only to say where the data and formats come from.

**No warranty.** The map files, routing packs, `index.json`, `states.geojson` and the code are provided "as is",
without warranty of any kind, express or implied. That includes accuracy, completeness, availability
and fitness for a purpose. OpenStreetMap data is made by volunteers and can be wrong, missing or out
of date. That applies to speed limits, one-way streets, signs, crossings and parking too. **Don't rely
on these maps or on directions computed from the routing packs for navigation safety or
emergencies.** Routes may be wrong, closed, unsafe or illegal. Obey road signs and local laws. In no event
will the maintainer be liable for any claim, damages or other liability arising from their use.

**Share-alike.** The data is under the [ODbL](https://opendatacommons.org/licenses/odbl/1-0/). You may use
the files freely, including commercially. If you publicly use a map made from them, show the credit
above. If you publicly share a changed or extended version of the *database* (rather than a map
image or app built on it), that version must also be under the ODbL. See the
[OSMF licence FAQ](https://osmfoundation.org/wiki/Licence/Licence_and_Legal_FAQ) for details.

**Privacy.** The release files are served by GitHub. This project collects no data about who
downloads them. GitHub's own [privacy statement](https://docs.github.com/site-policy/privacy-policies/github-general-privacy-statement)
applies to downloads.

## Contributions

This project is published for everyone to use but is maintained by one person, and it doesn't take
contributions: issues, pull requests and discussions are turned off.

## Licence

The code in this repository is under the [MIT licence](LICENSE). The map data is under the
[ODbL](DATA-LICENSE.md).
