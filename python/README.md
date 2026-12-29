# upslope

The sync, server and command-line tooling: every forecast model's runs archived for point forecasts and drawn
into map frames, and UW WRF images placed with hand-placed annotations.

```sh
uv run upslope sync                # one sync check of every model (or -m MODEL; --force): archive new runs, draw maps
uv run upslope sync-loop           # the sync: a check every 15 min, forever (--interval, --run-immediately, --workers)
uv run upslope serve               # API server and webapp (doesn't sync)
uv run upslope archive-check -m hrrr_3km     # read and standardize a run of a gridded model (--run, -o DIR to keep the store)
uv run upslope archive-dem                   # build and publish the elevation model (--work DIR to resume; -o DIR to keep it local; --bounds)
uv run upslope check-layers        # check every UW WRF layer's images exist upstream (--model, --run)
uv run upslope registration-error  # per-maptype fit error, in meters (--draft, --snapshot DIR)
uv run upslope georegistration upload DIR    # load a snapshot into storage (draft + published)
uv run upslope georegistration snapshot DIR  # save the published annotations to a directory
uv run upslope georegistration promote-examples  # draft an image for each configured maptype with none (--hour, --dry-run)
```

`registration-error` reads the annotations published in storage;
pass `--snapshot ../dev/georegistration` to use the repo's snapshot instead.

## Config

`config/forecast.yaml` (`upslope/config.py`; comments at its top say what every field means) is the single
source of truth for every model, what's archived from it and what the map shows of it:

```yaml
defaults:                    # settings models take unless they set their own
  region: [-154, 35, -104, 64]     # west, south, east, north: the area gridded models keep and draw
  start_times: [0, 6, 12, 18]
  keep_runs: 8               # newest complete runs kept, archived and on the map

variables:                   # the standard variables archived; point forecasts show these
  precipitation: {name: precipitation (water equivalent), units: mm, kind: sum, values: {step: 0.01, min: 0, max: 300}}

layers:                      # what the map shows, in the order it lists them
  3-hour-precip:             # in map URLs (/map/3-hour-precip?model=<model>); don't rename
    {name: 3-hour precipitation, group: Precipitation, from: precipitation, derive: sum, hours: 3,
     scale: precip_in, values: {step: 0.001, min: 0, max: 20}}
  model-snow: {name: 3-hour model snowfall, group: Snow}   # image-only: no `from`, only UW WRF draws it

default_model: uwwrf_4km     # the map's default model (see below)

models:
  - id: hrrr_3km             # in map URLs and storage keys; don't rename
    name: HRRR               # display only, on the map and in point forecasts
    source: {kind: dynamical, dataset: noaa-hrrr-forecast-48-hour-virtual}
    attribution: ...         # credit shown with the model's frames and point forecasts
    terrain: {field: geopotential_height_surface}
    leads: [{last: 48, step: 1}]
    variables:               # standard variable <- upstream field (and conversion)
      precipitation: {fields: [total_precipitation_run_total_surface], derive: run_total}
    map:
      layers: [3-hour-precip]          # or {id, hours} to draw other hours than the model's
  - id: uwwrf_4km
    name: UW WRF 4km
    source: {kind: uw_wrf}             # images placed with the annotations; nothing archived
    start_times: [0, 12]
    keep_runs: 14
    map:
      layers:
        - id: 3-hour-precip
          url: https://a.atmos.washington.edu/wrfrt/data/{init:%Y%m%d%H}/images_d3/wa_pcp3.{hour:02d}.0000.gif
          hours: {first: 6, last: 120}   # step defaults to 3, first to 0
          maptype: washington            # annotations to place the images with
```

A model's map layers are the map's choices: the viewer picks a layer (one of `layers`, under its `group` heading),
then a model among those that show it. `default_model` is the model the map opens on, and switches to when the
viewer's model lacks the layer they pick, unless they've chosen a default model of their own in the map's
settings. A model without `map` is archived for point forecasts only.

A gridded layer is drawn `from` archived variables, with one of a few derivations: `value`; `wind_speed` from u
and v; `sum`, a sum variable's amounts over the last `hours` hours; and `accumulated`, a sum variable's amounts
since the run started. Its `scale` (`upslope/sync/scales.py`) sets its colors and display units, and `values`
how its numbers are stored for the map's value readout: int16 steps of `step` in the scale's units, clamped to
`min`..`max` (`(max - min) / step` at most 65534). A model draws a layer at every lead time it can (a 3-hour sum
needs a lead time 3 hours earlier, so 6-hourly AIFS shows 6-hour precipitation), or at `map.hours`.

A UW WRF layer's `url` takes exactly two fields: `{init}`, the run's initialization time (a UTC datetime, so give
it a strftime format), and `{hour}`, the forecast hour.

The file is validated when it loads (ids, references between sections, units a scale can show, hours a layer can
be drawn at, URL templates), so a mistake fails at startup. Whether an upstream really has a field is checked
against live data: `upslope archive-check -m <model>` for a gridded model, `upslope check-layers` for UW WRF's
images.

## Georegistration

The UW WRF plots are drawn on the model's native grid, a Lambert conformal conic
projection on a 6370 km sphere (WPS namelist: `truelat1=30`, `truelat2=60`,
`stand_lon=-121`; see `WRF_LAMBERT_CRS` in `georegistration.py`). Because each
plot is axis-aligned with that grid, the sync fits only a scale and offset per
axis for each map type from the published annotations (pixel -> Lambert meters;
see below), then draws every image's tiles in Web Mercator (EPSG:3857) with
nearest-neighbour resampling, so the palette survives. Pixels outside the image
get an unused palette index, drawn transparent.

Each map type needs at least two control points; with three or more,
`registration-error` reports genuine residuals (geodesic meters at the control
points).

## Annotations

The control points live in the storage bucket under `georegistration/`, and are
edited through the admin API (the webapp's `/annotation` page):

| Key | Contents |
| --- | --- |
| `draft.json` | The shared working copy every edit goes to |
| `published.json` | What the sync places UW WRF images with |
| `history/<time>Z-r<rev>.json` | Every published version, with its note; never deleted |
| `images/<maptype>/<image>.gif` | Annotated images; never changed or deleted |

A document (`upslope/models/uw_wrf/georegistration_document.py`) holds landmarks
(`geographic_points`: key -> name, latitude, longitude) and, per maptype, its
images, each with at most one pixel annotation per landmark, plus a
`fit_threshold_m`. Every change to the draft increases its `revision`.
Publishing copies the draft to `published.json` (keeping its revision) and to
history. Each UW WRF run manifest records the revision it was placed with, and
the sync redraws the newest run when the revision changes, so a publish takes
effect at the next check (every 15 minutes).

`upslope/annotation_service.py` applies changes: they are serialized by a lock
(the server runs on one machine) and saved with S3 conditional writes, so a
write from another process is never lost. Publishing is refused if a maptype
can't be fitted (fewer than two control points), a configured layer's maptype
has no annotations, or an annotation names an unknown landmark. A maptype whose
mean fit error exceeds its threshold only produces a warning.

A new maptype in `config/forecast.yaml` therefore blocks publishing until it is
annotated. `upslope georegistration promote-examples` adds a frame (hour 6 by
default) from the first layer using each configured maptype that has no images
in the draft; annotate it on the `/annotation` page, then publish. Maptypes that
already have an image, annotated or not, are skipped.

### Admin API

`/admin/georegistration/...` on the server, behind `Authorization: Bearer
$ADMIN_TOKEN` (401 without a token, 403 with a wrong one, 503 if `ADMIN_TOKEN`
is unset). Changes return the new draft with its revision as the `ETag`, and
accept `If-Match: "<revision>"` to fail with 412 if the draft has moved on.

| Method and path | Purpose |
| --- | --- |
| `GET /draft` | The draft, with `published_revision` |
| `POST /draft/discard` | Reset the draft to the published document |
| `POST /draft/points`, `PUT`/`DELETE /draft/points/{key}` | Landmarks (delete also removes their annotations) |
| `PUT`/`DELETE /draft/maptypes/{m}/images/{i}/annotations/{point}` | A landmark's pixel on an image (`{pixel_x, pixel_y, replaces?}`) |
| `DELETE /draft/maptypes/{m}/images/{i}` | Remove an image from the draft |
| `PUT /draft/maptypes/{m}/fit-threshold` | `{meters}` (or `null`) |
| `GET /sources`, `POST /draft/images` | Promote a UW WRF image `{model, variable, hour}` (model and layer ids) from the model's latest complete run |
| `GET /images/{m}/{i}` | Image bytes |
| `GET /draft/fit` | Fit error per maptype, image and point |
| `POST /publish` | `{revision, note?}` -> `{history, warnings}` |
| `GET /history`, `GET /history/{id}`, `POST /history/{id}/restore` | Published versions; restore copies into the draft |

### Snapshot

`dev/georegistration/` in the repo is a snapshot (`document.json` plus
`images/`) for tests and the local stack, which uploads it into MinIO on first
start. Production never reads it.

## The sync

`sync-loop` (`upslope/sync/loop.py`) runs a check every 15 minutes, on the clock (`--interval`), and also at
startup with `--run-immediately`. It's its own process, apart from the server: in production the `sync` Fly
process group, on its own machine, so syncing never slows down requests (`fly.toml`); locally, `just up`'s `sync`
service. On that machine it runs under `upslope loops`, beside the [stations loop](#weather-stations): each loop
its own child process, restarted (after a backoff of 5 s, doubling up to 5 minutes while it keeps failing) if it
exits, so one crashing or running out of memory never stops the other. SIGTERM (a deploy) is passed on to both,
which are killed if they haven't exited within 20 s. `--only sync` or `--only stations` runs one of them. Exactly one may run, since two would race on indexes, manifests and retention; deploys pass
`--ha=false`. It's the only writer of `archive/` (private bucket) and `forecasts/` (public bucket). `sync` runs
one check and exits; both read storage settings from `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
`AWS_ENDPOINT_URL_S3`, `BUCKET_NAME` (the private bucket: annotations and the archive), `PUBLIC_BUCKET_NAME` (the
public bucket the map's forecasts go to) and, optionally, `AWS_REGION`. Put them in the repo-root `.env.local`
(gitignored; see `.env.example`); `just py-sync-once`, `just py-sync-loop` and `just py-serve` load it.

Each check, per model (`upslope/sync/driver.py`, three models at a time):

1. **Gridded models** (dynamical.org, Open-Meteo) walk their runs within `lookback_hours` (48), newest first,
   until `keep_runs` are accounted for, archiving the ones missing (see [Forecast archive](#forecast-archive)).
   Only complete runs are synced: dynamical.org's when `temperature_2m` has data at the last kept lead time,
   Open-Meteo's when the run's `meta.json` exists.
2. The newest archived run is then drawn into map frames from the local copy just written (or, if it was archived
   in an earlier check, a copy downloaded from the archive), so upstream data is read once for both point
   forecasts and the map. It's drawn again only if the map doesn't show it as the config would draw it now
   (each layer's `fingerprint`).
3. **UW WRF models** have nothing to archive: their newest run whose every layer's last hour is published is drawn
   from UW's images, downloaded from the run's own directory (`wrfrt/data/<YYYYMMDDHH>/`; UW's `timeindep/` copy
   is overwritten in place mid-run and mixes two runs), and placed with the published annotations. A layer whose
   maptype has no annotations is left out, with a warning. Without published annotations the models are skipped.
4. A drawn run's frames are uploaded, then its manifest; then `latest.json` points at it, and runs beyond the
   model's `keep_runs` are deleted (never the one `latest.json` names). The model's entry in `index.json` is
   refreshed.

The heavy steps run in worker processes (`upslope/sync/workers.py`, started with `spawn`, one per CPU or
`--workers`): archiving a run, and drawing a gridded layer (every hour of it) or a UW WRF image. They take and
return paths and small values, so arrays never cross a process boundary. Checking upstreams and storage happens
in threads. Nothing stops the loop:

- a model that fails is reported failed and the others carry on;
- a model still going after 60 minutes is reported failed and skipped until its work (which can't be stopped)
  finishes, and a check over 65 minutes is stopped (`CHECK_TIMEOUT`). What finished is kept;
- any other error is logged and recorded in the status.

Every request has a timeout:

- UW: 30 s, 10 s to connect;
- dynamical.org: 60 s per read and 180 s per operation, with Icechunk's own retries;
- Open-Meteo: per request, with whole files downloaded to disk;
- storage (boto3): 60 s, with standard retries.

Requests to UW, a single modest server, go through a shared throttle: at most 2 at once, started at least 0.2 s
apart (`models/uw_wrf/image_client.py`). 429, 5xx responses and connection errors are retried up to 4 tries, with
exponential backoff (2 s, 4 s, 8 s, with jitter, capped at 30 s) and honoring `Retry-After`; a 429 or 503 also
holds back every other UW request for the backoff.

Log lines of a check are tagged `[check N]`, and a model's lines also `[<model id>]`, so one check or model can be
followed through the interleaved logs. A check ends with a summary line: runs archived and drawn, failed and
skipped models.

As each check starts and finishes, the sync writes `forecasts/status.json` (`SyncStatus` in
`upslope/sync/manifest.py`). The server reports it at `/fx/status`:

```json
{
  "state": "failed",
  "check": 12,
  "started_at": "2026-11-08T14:00:00+00:00",
  "overdue_after": "2026-11-08T14:25:00+00:00",
  "finished_at": "2026-11-08T14:03:41+00:00",
  "next_check_at": "2026-11-08T14:15:00+00:00",
  "last_success_at": "2026-11-08T13:48:12+00:00",
  "consecutive_failures": 1,
  "error": null,
  "models": [
    { "id": "hrrr_3km", "state": "ok", "archived": ["2026-11-08 06Z"], "drawn": "2026-11-08 06Z", "frames": 382,
      "error": null, "warnings": [], "seconds": 141.2 },
    { "id": "uwwrf_4km", "state": "failed", "archived": [], "drawn": null, "frames": 0, "error": "HTTP 503",
      "warnings": [], "seconds": 102.5 }
  ]
}
```

- `state` is `running`, `ok`, or `failed` (the check as a whole, or some model).
- A model's `state` is `ok`, `skipped` (still busy from an earlier check, or no annotations are published) or
  `failed`. `warnings` say what was left out (variables an upstream lacks, lead times off the axis, missing
  terrain, UW WRF layers the annotations can't place).
- `overdue_after` is when to suspect the sync is stuck or down: the running check's time limit, or 10 minutes
  after the next check is due.

### Map frames

A frame is a [PMTiles](https://github.com/protomaps/PMTiles) archive of 512 px lossless WebP tiles in Web
Mercator (`upslope/sync/tiles.py`). A gridded field's run from zoom 0 to one zoom past the one whose pixels are about
as fine as its grid (so bilinear interpolation smooths its cells), but at least 4 (zoom 6 for HRRR and HRDPS, 4 for
the 0.25° models); a UW WRF image's to its own resolution; never past 9. Every zoom deeper is 4x the pixels to draw
over the whole region. Each zoom is drawn straight from the source grid:
gridded fields bilinearly at and beyond the grid's resolution and averaged below it, then colored with the
layer's scale; UW WRF images nearest-neighbour, keeping their palette. Tiles with nothing on them are left out (a
frame with nothing at all keeps one transparent tile). The map reads a frame a tile at a time with HTTP range
requests, so it loads only the tiles in view, at the zoom it shows.

A gridded frame also has value tiles, for the map's readout: a PMTiles archive at one zoom, the grid's own
resolution (`zoom` in the manifest's `values`), drawn nearest-neighbour so each pixel is a model cell's own number. A pixel with alpha 0 has no data; otherwise its
red and green channels hold a 16-bit code `n = r * 256 + g`, and the value is `(n - 32768) * scale + offset` in
the legend's units (`values` in the manifest).

### Storage layout

Runs live under `forecasts/` in the public bucket (`PUBLIC_BUCKET_NAME`), laid out like open-meteo's
[`data_spatial/`](https://github.com/open-meteo/open-data#data-organization). Browsers read it directly, at
`PUBLIC_DATA_URL`, so nothing else ever goes in it: annotations and the archive stay in the private bucket
(`BUCKET_NAME`), which only the server and the sync read.

| Key | Contents |
| --- | --- |
| `forecasts/status.json` | The sync's health: its last check's outcome, per model (above) |
| `forecasts/index.json` | Every map model's `latest.json` and kept runs in one object, for `/fx/status` (below) |
| `forecasts/<model>/latest.json` | The newest drawn run: `{model, initialized, path, updated_at}` |
| `forecasts/<model>/<YYYY>/<MM>/<DD>/<HHMM>Z/manifest.json` | The run's layers and frames (below) |
| `forecasts/<model>/<YYYY>/<MM>/<DD>/<HHMM>Z/<layer>/<YYYY-MM-DDTHHMM>-<digest>.pmtiles` | A frame's tiles, named by valid time (UTC) and content (and `...-<digest>.values.pmtiles`, its value tiles) |

Frames are named by the first 16 hex digits of their content's SHA-256, so a redrawn frame gets a new name and a
cached one is never stale. They're uploaded with `Cache-Control: public, max-age=31536000, immutable`. The JSON
files are rewritten in place and uploaded with `Cache-Control: no-cache`, so browsers revalidate them with their
ETags every time.

`index.json` (`ForecastIndex`) exists so the server reads one object instead of listing every frame of every model
to find its runs. As each model's check finishes, the sync re-reads that model's pointer and runs from storage and
rewrites the index if its entry changed, so the index can't drift from the files; the per-model files stay the
source of truth.

A run's manifest is written after its frames are uploaded, and `latest.json` points at it only then, so a reader
following the pointers never finds a missing file. `latest.json` never moves to an older run.

A run is drawn again when its layers no longer match what the config (and, for UW WRF, the annotations) would
produce. Each manifest layer records its `fingerprint` (`MapLayer.fingerprint`: the frame format, the layer's
derivation, scale, value encoding and hours, and for a gridded model the archive's fingerprint, or for UW WRF its
URL template and maptype; not its name), and the manifest records the annotation revision. This applies to the
newest run; older runs keep what they were drawn with until they're deleted. Production also checks at startup
(`sync-loop --run-immediately`), so a deploy that changes `config/forecast.yaml` takes effect right away.

#### The public bucket

The public bucket needs public read, and a CORS rule allowing `GET` and `HEAD`
from the app's origin (and `http://localhost:5173` for the dev server), with the
`Range` request header, exposing `ETag`, `Content-Range` and `Content-Length`:
the map fetches manifests and frame tiles cross-origin, by range. Locally,
`just up` creates an anonymously readable `upslope-data-public` bucket in MinIO.

### Migrations

When the map's format changes, a one-off script in `migrations/` converts (or
deletes) the runs already in the bucket, so the webapp only ever reads one
format. They're run by hand (`just py-migrate <name>`), alongside the running
sync; see [`migrations/README.md`](migrations/README.md) for how they stay out
of its way.

### Run manifest

```json
{
  "model": "hrrr_3km",
  "name": "HRRR",
  "initialized": "2026-10-29T00:00:00+00:00",
  "registration_revision": null,
  "updated_at": "2026-10-29T02:02:10+00:00",
  "layers": [
    {
      "id": "surface-temp",
      "name": "Surface temperature",
      "fingerprint": "3f9c0d6e1a2b4c5d",
      "hours": [0, 1, 2, ...],
      "bounds": [-127.3, 41.2, -112.6, 50.3],
      "minzoom": 0,
      "maxzoom": 6,
      "extent": [[lon, lat], ...],
      "frames": [{ "hour": 6, "valid": "2026-10-29T06:00:00+00:00",
                   "tiles": "surface-temp/2026-10-29T0600-<digest>.pmtiles",
                   "values": "surface-temp/2026-10-29T0600-<digest>.values.pmtiles" }, ...],
      "maptype": null,
      "legend": {"units": "°F", "stops": [...], "decimals": 0, "continuous": true, "ticks": [...]},
      "values": {"scale": 0.1, "offset": 30, "zoom": 5}
    }
  ],
  "attribution": "NOAA NWS NCEP HRRR data processed by dynamical.org ..."
}
```

`hours` lists every hour the layer has a frame for. `bounds` (west, south, east, north, in degrees), `minzoom` and
`maxzoom` say where its tiles are; the map stretches the `maxzoom` tiles when zoomed in further. `extent` outlines
where the frames have data: the source grid's edges (the UW image, or the model's window of its grid) in their
native projection, 16 points to an edge, clockwise from the top-left; the map draws it. Frame paths are relative
to the run's folder. `registration_revision` is the annotations' revision for UW WRF models, and null for others;
`maptype` likewise.

Gridded layers also have:

- `legend`: `{"units": "°F", "stops": [{"value": 32, "color": "#ffffff"}, ...], "decimals": 0,
  "continuous": false, "ticks": null}`; each color applies from its value up to the next stop's. A scale sampled
  finely along a ramp (temperature, every 2 °F) is `continuous`: the map draws its legend as a gradient labelled
  at `ticks`. Temperature and snowfall use the webapp's design ramps, written in OKLCH and converted to hex
  (`oklch_ramp` in `upslope/sync/scales.py`).
- `values`: `{"scale": 0.1, "offset": 30, "zoom": 5}`, how the frames' value tiles store numbers, and their zoom (see
  [Map frames](#map-frames)).

`attribution` is the model's `attribution` from the config (credit a license requires), shown on the map.

### Forecast API

| Method and path | Purpose |
| --- | --- |
| `GET /fx/status` | Each map model's `layers` (layer ids), `latest` run and kept `runs` (`{initialized, path}`); the `variables` (the layers the map shows, `{id, name, group, short}`), `default_model` and `domain` (`[west, south, east, north]` of the area point forecasts cover) from the config; and the sync's health (`sync`, `sync_overdue`), from memory; refreshed in the background every minute |
| `GET /fx/point?lat=&lon=` | Every archived model's forecast at a point, for charts comparing models (below). Options: `elevation` (metres, instead of the DEM's), `interpolate=true`, `models` and `variables` (comma-separated ids) |

#### Point forecasts

`/fx/point` answers from each archived model's newest run (see Forecast
archive), which the server keeps on local disk with the elevation model:
`ArchiveCache` (`upslope/archive/cache.py`) checks every model's `index.json`
and `archive/dem/index.json` each minute (with ETags), downloads anything new
beside the current copy and swaps it in once complete. The run before is kept
until the next swap; older ones are deleted. The folder is `ARCHIVE_CACHE_DIR`:
in production a Fly volume (`archive_cache`, mounted at `/data` on the web
machine), so a restart reuses what's on disk. Without it, `/fx/point` answers
503. A fresh disk downloads everything (a few GB with the DEM) in the
background; requests wait up to 15 s for it, then list models still
downloading as `loading`.

A point reads one cell of every variable straight from the run's shard files
(`upslope/archive/shards.py`): each array's shard indexes are read and
checksummed once when a run is opened, then a read is one `pread` and one Blosc
decode per inner chunk, several times faster than through zarr-python (about
6 ms instead of 50 for HRRR). Only the layout `RunWriter` writes is read this
way; an array stored any other way logs a warning when the run is opened and is
read through zarr. Each response has a `Server-Timing` header,
`read;dur=12.3, build;dur=4.5, total;dur=17.9` in milliseconds: reading the
models and the elevation, building the response, and the whole handler (before
JSON encoding and compression).

The response (`upslope/archive/point.py`) puts every model on one hourly axis,
grouped by variable, so a chart for a variable plots each model's series
against the same times:

- `point`: `lat`, `lon`, `elevation_m` and `elevation_source` (`usgs_3dep`,
  `copernicus_glo30`, `request`, or null when unknown).
- `times`: the hourly axis, Unix seconds, from the first hour any model has a
  value to the last.
- `variables`: `{id: {name, units, kind, series: {model: [value or null per
  hour]}}}`, in standard units, rounded to each variable's stored step. `kind`
  is `instant`, `sum` / `mean` over the interval ending at each value, or
  `total` (running totals since `accumulation_start`, the newest run's start,
  so every model's total covers the same hours). Derived on the server:
  `wind_speed_10m`, `wind_direction_10m` (from, degrees),
  `precipitation_accumulated`, `snowfall_water_equivalent_accumulated`.
- `models`: `{id: {name, init_time, steps: [{until_hour, step}], cell: {lat,
  lon, elevation_m}, adjustment, attribution}}`. `adjustment` says whether
  values were moved from the model's terrain (`cell.elevation_m`) to the
  point's elevation: `{applied: true, method: "standard_lapse_rate",
  lapse_rate_k_per_km: 6.5, delta_m, variables}` (temperature at 6.5 K/km, dew
  point at 1.8 K/km and capped at the temperature, humidity recomputed), or
  `{applied: false, reason}` (`no model terrain`, `point elevation unknown`).
- `missing`: `{model: reason}` for models left out: `outside the model's
  region`, `no archived run`, `loading`, `no data at this point`.
- `interpolated`: without `interpolate`, a model's values sit at the hours it
  forecasts and other hours are null; with it, the hours between are filled (a
  sum split evenly over its interval, a mean repeated, an instant value
  interpolated linearly). `steps` shows which hours are the model's own.

`scripts/benchmark_point_api.py` times `/fx/point` at six Cascade and Olympic
points and four across the wider domain (Taos, Rogers Pass, Hatcher Pass, Mount Spurr) (production by default; `--base-url` for another server) and compares
each model's forecast with Open-Meteo's for the same model at the same
elevation: `uv run scripts/benchmark_point_api.py` from `python/`.

`data_url` is where the webapp loads manifests
(`<data_url>/<model>/<run path>/manifest.json`) and frame tiles (their paths are
relative to the run's folder) from: `PUBLIC_DATA_URL`, the public bucket's
`forecasts/`. The server won't start without it.

The server builds the status from `index.json` and `status.json`, which a
background task re-reads every 60 seconds with their ETags, so a request never
waits on storage and an unchanged file costs one small request. Until the sync
first writes the index (in a new bucket), no runs are listed. With the index
written once per model check, a running check's progress shows up when that
model finishes.

`sync` is `status.json` (see [The sync](#the-sync)), or null if the sync has
never run. `sync_overdue` is true once `sync.overdue_after` has passed without a
newer status: the sync is stuck or down.

## Forecast archive

The sync keeps the newest runs of each gridded model as Zarr v3 stores in the private bucket, all in one
standard form: the same variable names, units, accumulation conventions and encoding, whether a run came from
dynamical.org or Open-Meteo's open data. The server answers point forecasts (`/fx/point`) from them, and the map's
frames are drawn from them. The design, the chunking benchmarks and the size estimates are in
[`docs/zarr_architecture.md`](../docs/zarr_architecture.md).

The config's `variables` are the standard variables (units, `kind`: `instant`, or a `sum` or `mean` over the
interval ending at each lead time, and `values`: int16 steps). Each gridded model gives its `source`
(`{kind: dynamical, dataset}` or `{kind: openmeteo, domain}`), `region`, `leads` (the lead-time axis every run is
stored with) and `variables`: for each standard variable, the upstream field(s) and how they're converted
(`derive`: `run_total`, `rate`, `reset_6h_mean`, `run_total_mean`, `grid_wind_u/v`, `speed_direction_u/v`,
`freezing_level`). `defaults` give the chunk shape (`chunks: {leads, rows, cols}`), the shard size in grid cells
(`shards: {rows, cols}`), `keep_runs` (8) and `runs_per_check` (2), which a model may override.

Each model's `terrain` is its surface height, stored with every run so point
forecasts can adjust temperatures from the model's surface to a point's
elevation: `{field: <name>}` reads an upstream field of the run (its first lead
time with data), and `{openmeteo: <domain>}` reads Open-Meteo's static
`data/<domain>/static/HSURF.om` (the sea at 0 m), used only where its grid's
cells line up with the run's to within a tenth of a cell. The model's own field
comes first; HRDPS (none on dynamical.org), IFS and NBM use Open-Meteo's. A run
whose terrain can't be read is still archived, without it, and the check's
status says why.

`archive-check -m <model>` reads and standardizes every variable of a run, and
its terrain, from the live source and reports missing fields, units that don't
convert, lead times off the axis, and each variable's range; it writes nothing
to storage.

### Archiving

In each sync check, per gridded model:

1. Walk the model's runs within `lookback_hours` (48), newest first, until `keep_runs` are accounted for. A run
   already archived under the current config is kept; one archived under an older config (its `fingerprint`
   differs) or not yet archived is archived once its source has it complete. At most `runs_per_check` are
   archived per check, so a backlog fills over a few checks.
2. Archiving a run (`upslope/archive/run.py`, in a worker process) reads each variable's upstream fields over the
   region (a dynamical.org variable at every lead time at once; an Open-Meteo file downloaded whole and cropped),
   standardizes it (`archive/conversions.py`), and writes it to a local store one variable at a time, then the
   model's terrain. A variable whose field the source lacks, or terrain that can't be read, is left out and
   reported in the status. A region reaching past the model's grid is cut to it (`archive/window.py`).
3. The store is uploaded, the run is listed in the model's `index.json`, and runs beyond `keep_runs` are dropped
   from the index and then deleted. Run folders the index doesn't list (from an archive that stopped part way)
   are deleted.

### Elevation model

Point forecasts adjust temperatures from a model's terrain to a point's own
elevation, taken from one DEM over the archived models' area: USGS 3DEP
1 arc-second (bare earth, which covers the US and southern BC), with
Copernicus GLO-30 (a surface model that includes the tree canopy) where 3DEP
has no data. Both have 1° tiles in public buckets. The DEM uses 3DEP's
1 arc-second (~30 m) grid, so 3DEP cells are copied as they are. GLO-30's cells
are half a cell off that grid, so each DEM cell takes the mean of the 2 × 2
GLO-30 cells around it. North of 50°N GLO-30's cells are wider in longitude
(1.5 arc-seconds to 60°N, 2 to 70°N), so there the mean is weighted by distance
along the row. (3DEP's 1 arc-second tiles also cover much of southern Canada,
the Yukon and Alaska.) Heights are whole metres, and cells neither covers
(the sea) are empty. A `source` array records where each cell came from
(`upslope/archive/dem.py`).

It changes only when rebuilt by hand: `upslope archive-dem` downloads every
tile, builds the store locally and publishes it. The build is uploaded first,
then named in `archive/dem/index.json`, and only then are older builds deleted.
A large area means tens of GB of tiles and hours, so give `--work DIR`: each
finished tile is recorded beside the store, and running again with the same
folder resumes the build (the folder's copy is deleted once published).
`-o DIR` writes the build locally (resumably) and doesn't publish it;
`--bounds W S E N` builds another area.

### Archive layout

| Key (private bucket) | Contents |
| --- | --- |
| `archive/<model>/index.json` | The model's runs, newest first: `{init_time, fingerprint, archived_at, variables}` |
| `archive/<model>/runs/<YYYYMMDDTHH>.zarr/` | One run (below) |
| `archive/dem/index.json` | The current elevation model build: `{build, built_at, bounds, cells}` (cells by source) |
| `archive/dem/<YYYYMMDDTHHMM>.zarr/` | One build: `elevation` (`(y, x)` int16 metres, -32768 where unknown) and `source` (uint8: 0 none, 1 3DEP, 2 GLO-30), each 1° tile one shard; `y`, `x` (latitude north to south, longitude), `spatial_ref`, attribution |

A run's chunks are uploaded first, then each array's `zarr.json`, then the
root `zarr.json` with the consolidated metadata; the index lists a run only
once it's uploaded and stops listing it before it's deleted or replaced.

A run is a Zarr v3 group:

| Array | Contents |
| --- | --- |
| `<variable>` | `(lead_time, y, x)` int16: CF `scale_factor`/`add_offset` from the variable's `values`, `_FillValue` -32768, `units`, `long_name`, `cell_methods` for sums and means, `source` (the upstream fields and derivation) |
| `lead_time` | Hours since the run started: the model's whole lead axis, so runs line up; lead times a run lacks are empty |
| `init_time` | The run's start (CF time) |
| `y`, `x` | Cell centres in the grid's CRS; `y` north to south |
| `spatial_ref` | The grid's `crs_wkt` and GDAL `GeoTransform` |
| `surface_height` | `(y, x)` int16: the model's terrain in whole metres (CF encoding as for variables), `source` saying where it came from; absent if it couldn't be read |

Group attributes: `model`, `source`, `init_time`, `fingerprint`,
`archived_at`, `attribution`, `layout_version`. Variables are chunked by the
config's chunk shape, and each shard (one object) holds every lead time of up
to `shards` rows by cols, so a point's series and one lead time's map each read
a few chunks of one object. Open a run with
`xr.open_zarr(store, consolidated=True)`.

Standard conventions: accumulations are the amount (or mean) since the
variable's previous lead time with data, so summing a run's values gives its
total whatever the model's step or reset convention; winds are earth-relative
(grid-relative HRRR and RRFS winds are rotated; HRDPS and NBM winds are
converted from speed and direction); the freezing level is 0 at or below the
surface; values beyond a variable's `values` range are clamped to it.

## Weather stations

Weather stations' observations (`upslope/stations/`) are read from each network's upstream, normalized to the
observed variables in `config/forecast.yaml` (`stations`) and stored hourly in the private bucket, so the server
never waits on an upstream and the history doesn't depend on how long each keeps it.

| Network | Source | Stations |
| --- | --- | --- |
| `nwac` | the snowobs weather API (`api.snowobs.com/wx/v1`, needs `SNOWOBS_TOKEN`) | NWAC's, in WA and OR |
| `snotel` | the NRCS AWDB REST API (`wcc.sc.egov.usda.gov/awdbRestApi`) | every active SNOTEL station (`SNTL`), all states |

`stations-loop` (`upslope/stations/loop.py`) checks every network every 15 minutes, on the clock, and runs beside
the sync under `upslope loops` (see [The sync](#the-sync)); `stations` runs one check and exits (`-n <network>` for
one, `--hours N` to read further back than each network's `lookback_hours`, a backfill). Networks are checked
concurrently and one failing never stops the others. Each check, per network:

1. List its stations (snowobs' `station/data/current/`; AWDB's `stations?stationTriplets=*:*:SNTL&activeOnly=true`).
2. Read the last `lookback_hours` (6) of values, so late and revised ones are picked up: snowobs' timeseries for
   up to 60 stations a request, AWDB's `/data` in batches under its limit of 1000 station-elements, three at once.
3. Normalize (`upslope/stations/normalize.py`):
   - Each upstream field becomes the observed variable its network maps it to, in the variable's units (US units
     are converted).
   - Each value is put on the nearest hour (UTC; AWDB's local standard times are converted with each station's
     offset) if it's within 10 minutes of one.
   - A gauge's running total (`derive: increments`, SNOTEL's `PREC`) becomes hourly amounts: how far the total rose
     above the highest it had been, so jitter isn't counted, with a drop of more than 25 mm read as a reset.
   - Values outside the variable's `valid` range are kept, flagged `range`. Datalogger missing codes (-7999) are
     left out.
4. Merge the values into the day files they fall on (a value for the same station, sensor and hour replaces the
   stored one; values are never deleted), then update the catalog and status.

A station's id is `<network>-<upstream id>`: `nwac-28`, or `snotel-679-wa` for AWDB's `679:WA:SNTL`. Each sensor
is one observed variable, keyed by its id; a view (`stations.views`, a composite of several stations' sensors such
as a sheltered plot's snow and a ridge's wind) keys them `<variable>@<label>`. A station the upstream stops listing
stays in the catalog, inactive, as does a sensor that goes quiet.

### Observations layout

| Key (private bucket) | Contents |
| --- | --- |
| `observations/catalog.json` | Every network's stations: `{stations: [{id, name, lat, lon, elevation_m, sensors: [{id, variable, units, upstream, derived}], network, upstream_id, timezone, region, country, operator, active, last_obs, listed_by}], updated_at}`. `listed_by` names the other networks whose upstream lists the station too: NWAC's snowobs feed lists the SNOTEL stations NWAC uses, so those are `["nwac"]` |
| `observations/status.json` | The stations loop's health: `{check, finished_at, next_check_at, networks: [{id, state, checked_at, seconds, stations, values, newest_obs, last_success_at, consecutive_failures, error}]}` |
| `observations/hourly/<network>/<YYYY>/<YYYY-MM-DD>.parquet` | One UTC day of a network's values: rows of `station` (string), `sensor` (string), `time` (int64, Unix seconds on the hour), `value` (float32, in the variable's units), `flag` (string, null when the value looks right), sorted by station, sensor and time; zstd-compressed |

Times are Unix seconds, as in point forecasts. Only values that exist are stored, so an hour with nothing has no
row. A day's file is rewritten by every check that reads values on it, so today's changes every 15 minutes and older
days settle once the upstream stops revising them. Read one with `pyarrow.parquet.read_table`, or
`just py-stations-once` to fill a local bucket.


### Observations API

The server answers `/obs` from memory: `ObservationsCache` (`upslope/server/observations.py`) holds the catalog,
the stations loop's status and the last 14 days of every network's day files, refreshed every 60 seconds with
ETags (today's and yesterday's every time, older days every tenth refresh, to pick up a backfill). Older days are
read from storage when a request needs them, and the last 64 are kept. Values are in each variable's units (metric;
see `/obs/variables`), and times are Unix seconds, as in point forecasts. Responses about the last two days are
`Cache-Control: public, max-age=60`, and older ones `max-age=3600`.

| Route | Answers |
| --- | --- |
| `GET /obs/variables` | `{variables: [{id, name, units, kind, forecast, valid}], networks: [{id, name, attribution, url}]}` |
| `GET /obs/status` | The stations loop's `status.json` (above), or null before its first check |
| `GET /obs/stations` | `{stations: [Station]}`: every station, then the views (`kind: view`, with `stations` and sensors `<variable>@<label>`, each carrying its `station`, `label` and `elevation_m`). Filters: `network` (comma-separated), `kind` (`station` or `view`), `bbox` (`west,south,east,north`), `q` (words that must all be in the id, name, region, network or operator), `active`. `format=geojson` gives a FeatureCollection of points |
| `GET /obs/stations/{id}` | One station or view |
| `GET /obs/latest` | `{generated_at, hours, stations: [{id, last_obs, summary: {<sensor>: {latest, latest_time, count, min, max, change, total}}}]}` over the last `hours` (1–168, default 24), for every station and view or those in `ids` / `network`. Flagged values are left out. Fields that don't apply are left out: instant variables have `min`, `max` and `change` (newest less oldest); `mean` ones `min` and `max`; `max` ones (gusts) `max`; `sum` ones (precipitation) `total` |
| `GET /obs/stations/{id}/timeseries` | `{station, times, series: {<sensor>: [value or null per time]}, units: {<sensor>: units}, flags: {<sensor>: {<index>: reason}}, attribution: [...]}` from `start` to `end` (Unix seconds or ISO 8601; default the 72 hours to now), at most 31 days. `variables` picks sensors by sensor id or variable id. `format=csv` gives a column per sensor, `time` as ISO 8601 UTC, with the attribution in `X-Data-Attribution` |

An unknown station is a 404, and a bad time or a range over 31 days is a 400. Without `stations` in the config,
`/obs` answers 503.
