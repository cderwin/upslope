# upslope

Mountain weather forecasts. upslope archives each new run of several forecast
models (HRRR, RRFS, GFS, ECMWF, HRDPS, NBM) for point forecasts, draws their
maps, places the University of Washington WRF forecast plots on a real map
projection using hand-placed control points, and serves it all as animated
overlays on a MapLibre map.

The core of the project is the **Python backend** in `python/`. The Vue webapp in
`webapp/` is a thin client over it.

## How it works

```
dynamical.org, Open-Meteo     UW WRF plots (GIF) + annotations (control points)
        │                              │
        ▼                              ▼
  upslope sync-loop ── each complete run, read once ──┬─► archive/ (Zarr runs) ─► private bucket ─┐
                                                       └─► PMTiles frames + manifest.json ─► public bucket
                                                                                       │      │  │
  upslope serve (Litestar) ◄── index.json, status.json ────────────────────────────────┘      │  │
    ├── /fx/status      each model's latest and kept runs, the sync's health and              │  │
    │                   data_url, where the browser loads manifests and tiles from ◄───────────┘  │
    ├── /fx/point       every archived model's forecast at a point (newest runs, on local disk) ◄─┘
    ├── /admin/...      annotation editing API (bearer token)
    ├── /health
    └── /               built webapp (/map, /annotation)
```

- **Config** (`python/config/forecast.yaml`, `upslope/config.py`): the single
  source of truth for every model, the variables archived from it and the layers
  the map shows of it.
- **Sync** (`upslope/sync/`, `upslope sync-loop`): a separate process, on its own
  Fly machine, that checks every model for new complete runs every 15 minutes.
  A gridded run is read from its source once: archived as Zarr (`upslope/archive/`)
  for point forecasts, then drawn from that copy into map frames, a PMTiles
  archive of WebP tiles per frame. UW WRF plots are placed with a pixel →
  Lambert-conformal transform per map type, fitted from the published control
  points. It shares only the buckets with the server, and records its health in
  `forecasts/status.json`, which `/fx/status` reports.
- **Stations** (`upslope/stations/`, `upslope stations-loop`): weather station observations (NWAC's stations
  through the snowobs API, every SNOTEL station through NRCS AWDB), read every 15 minutes, normalized to one set
  of variables and units and stored hourly as Parquet in the private bucket. It runs beside the sync on the sync
  machine, under `upslope loops`, each in its own process.
- **Server** (`upslope/server/`): a Litestar process that serves the API and webapp.
- **Annotations** (`upslope/annotation_service.py`, `upslope/clients/annotations.py`):
  a versioned draft/publish workflow stored in S3, edited through the admin API
  and the webapp's `/annotation` page.

Details on georegistration, storage layout, the admin API and the manifest format
are in [`python/README.md`](python/README.md). The webapp is documented in
[`webapp/README.md`](webapp/README.md).

## Repository layout

| Path | Contents |
| --- | --- |
| `python/` | The `upslope` package: CLI, sync, archive, server, tests (uv project) |
| `python/config/forecast.yaml` | Every model, the variables archived from it and the layers the map shows |
| `dev/georegistration/` | Annotation snapshot for tests and the local stack (never deployed) |
| `webapp/` | Vite + Vue 3 + TypeScript front end |
| `justfile` | Every common task; run `just` to list them |
| `nushell/upslope/` | Nushell module (`use upslope`, with the repo's `nushell/` in `NU_LIB_DIRS`; or `use nushell/upslope` from the repo root): `upslope status [-n]` (each model's last sync check, newest archived and map runs, frame format and stray run folders, from the API and both buckets), `upslope logs [group]` (Fly logs in a TUI with search, a tab per process group without one; `--plain` for records), `upslope ls [-p] <dir>` and `upslope cp [-p] [-r] [-d] <key> [dest]` (the buckets in `.env.local`; `-d` returns the parsed contents), `upslope migrate <name>` (`python/migrations/`) |
| `Dockerfile`, `compose.yaml`, `fly.toml` | Image, local stack, and Fly.io deployment |

## Getting started

Requirements: [uv](https://docs.astral.sh/uv/), Python 3.12, [just](https://just.systems/),
Docker (for the local stack), and Node 24 (for the webapp).

```sh
cp .env.example .env.local   # fill in what you need; just loads it for every recipe
just py-sync                 # install the Python environment
just py-test                 # run the backend tests (no network or credentials needed)
```

### Run the full stack locally

```sh
just up        # MinIO + server + sync; seeds annotations from dev/georegistration and syncs at startup
               # map: http://localhost:8000/map   admin token: upslope-local-admin
just watch     # the same, but rebuild the server and sync whenever you edit their source
just logs      # follow logs
just reset     # stop and wipe MinIO so the next `up` starts fresh
just clean     # remove the old upslope images each rebuild leaves behind (they fill Docker's disk)
```

### Run pieces directly

```sh
cd python
uv run upslope --help
uv run upslope registration-error --snapshot ../dev/georegistration
just py-sync-once -m hrrr_3km                      # one sync check against the buckets in .env.local
just py-serve                                      # server against the bucket in .env.local
```

For webapp development, run `just web-dev` alongside the local stack.

## Configuration

All settings come from the environment (see [`.env.example`](.env.example)):

| Variable | Used for |
| --- | --- |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL_S3`, `AWS_REGION`, `BUCKET_NAME` | S3/Tigris storage; `BUCKET_NAME` is the private bucket, for annotations |
| `PUBLIC_BUCKET_NAME` | The publicly readable bucket the sync writes map forecasts to (required) |
| `PUBLIC_DATA_URL` | Where browsers load forecast files from: the public bucket's `forecasts/` (required) |
| `ADMIN_TOKEN` | Bearer token for `/admin` and the annotation page; unset disables them |
| `VITE_MAPTILER_KEY` | MapTiler API key for the map's basemap and terrain, baked into the webapp at build time |
| `UPSLOPE_WEBAPP_DIST` | Where the server finds the built webapp (set in the Docker image) |

## Testing

```sh
just test            # backend tests + webapp typecheck
just py-test -k admin  # pass pytest arguments through
```

Backend tests use an in-memory S3 stand-in (`python/tests/conftest.py`) and the
`dev/georegistration` snapshot, so they run offline in a few seconds.

## Deployment

Production runs on Fly.io: one always-on web machine (it serializes annotation
edits with an in-process lock) and one sync machine (`fly.toml`).

```sh
fly storage create                # once: provisions Tigris and sets the AWS_* secrets
fly secrets set ADMIN_TOKEN=...   # once
# once: the public forecasts bucket (public read, CORS for GET/HEAD with Range from the app's origin; see python/README.md)
fly secrets set PUBLIC_BUCKET_NAME=upslope-data-public PUBLIC_DATA_URL=https://upslope-data-public.t3.tigrisfiles.io/forecasts
fly volumes create archive_cache --size 40 --region sjc   # once: the web machine's cache of runs and the DEM
```

**Merging to `main` deploys.** GitHub Actions (`.github/workflows/`) runs:

| Workflow | When | What |
| --- | --- | --- |
| `ci.yml` | Every pull request | Backend tests and webapp typecheck (same as `just test`) |
| `deploy.yml` | Push to `main`, or run by hand from the Actions tab | `ci.yml`, then `flyctl deploy --remote-only --ha=false` |

Deploys run one at a time and are never cancelled midway. They need two
repository secrets (Settings → Secrets and variables → Actions):

- `FLY_API_TOKEN`: a deploy token scoped to the app, from `fly tokens create deploy -a upslope`
- `VITE_MAPTILER_KEY`: the MapTiler API key for the basemap and terrain, baked into the webapp at build time

To deploy by hand from your machine (for example if Actions is down), run
`just deploy`, which uses `VITE_MAPTILER_KEY` from `.env.local`.
