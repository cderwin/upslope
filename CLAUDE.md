# CLAUDE.md

Guidance for AI coding agents working in this repo. Read `README.md` for the
overview; `python/README.md` is the reference for georegistration, storage
layout, the admin API and the manifest format.

## Priorities

1. **The Python backend (`python/upslope/`) is the core.** Most work lands there.
   The webapp (`webapp/`) is a thin client: keep business logic and validation on
   the server.
2. Keep changes small and focused. Don't refactor, rename or reformat code you
   weren't asked to touch.
3. Verify before reporting done: run the tests (below) and say what you ran.

## Commands

Run from the repo root with `just`, or from `python/` with `uv`. Never use bare
`pip` or `python`; the environment is managed by uv.

```sh
just py-test                  # all backend tests (~5s, offline)
just py-test -k annotation    # subset; args pass through to pytest
just test                     # backend tests + webapp typecheck + style lint
cd python && uv run upslope --help
cd python && uv add <pkg>     # add a dependency (updates pyproject.toml and uv.lock)
```

`just py-sync-once` / `just py-sync-loop` / `just py-stations-once` / `just py-stations-loop` / `just py-serve` / `just deploy` talk to real storage or
production. Don't run them unless asked. `just up` runs everything locally
against MinIO and is safe. Merging a PR to `main` deploys to production
(`.github/workflows/deploy.yml`), so don't merge without being asked.

## Backend map

| Path | Role |
| --- | --- |
| `cli/` | Click commands; `cli/main.py` registers them. `cli/__init__.py` holds repo paths (`PROJECT_BASE`, `DEFAULT_CONFIG`, `DEV_GEOREGISTRATION`) |
| `server/app.py` | `create_app()`: Litestar app and lifespan (the server doesn't sync) |
| `server/admin.py` | Admin API controller; maps `AnnotationError` subclasses to HTTP status codes |
| `server/forecast.py`, `server/point.py`, `server/frontend.py` | Forecast API (`/fx/status` from `forecasts/index.json` and `status.json`, refreshed in the background), point forecasts (`/fx/point`), webapp serving |
| `config.py` | Loads and validates `config/forecast.yaml`: models, the variables archived and the map's layers, each map layer resolved per model (`MapLayer`) with its fingerprint |
| `sync/` | The sync process (`upslope sync-loop`): `loop.py` (checks on the clock, `forecasts/status.json`), `driver.py` (per model: archive new complete runs, draw the newest one's map, publish manifests, `latest.json`, `index.json`, retention), `workers.py` (the process pool), `frames.py` (drawing a gridded layer from an archived run, or a UW WRF image), `tiles.py` (PMTiles pyramids and value tiles), `scales.py` (color scales), `manifest.py` (manifest, index and status schemas) |
| `schedule.py` | Running checks on the clock |
| `supervisor.py` | `upslope loops`: runs `sync-loop` and `stations-loop` as child processes on the sync machine, restarting either if it exits |
| `stations/` | Weather station observations (`upslope stations-loop`): `spec.py` (catalog and status schemas), `sources/` (snowobs for NWAC, NRCS AWDB for SNOTEL), `normalize.py` (observed variables, units, the hourly axis, gauge increments, range flags), `loop.py` (checks on the clock) |
| `clients/observations.py` | `ObservationStore`: `observations/` in the private bucket (catalog, status, hourly Parquet day files per network) |
| `archive/` | The forecast archive: standardized Zarr runs per model in the private bucket, and point forecasts from it. `conversions.py` (derivations, units, lead axis), `run.py` (archiving one run), `sources/` (dynamical.org with its catalog, Open-Meteo), `window.py` (a region's window of a grid), `writer.py`, `store.py`, `point.py`, `cache.py` (the server's local copies), `dem.py` |
| `annotation_service.py` | All annotation edits/publishing (async, locked, conditional writes) |
| `clients/storage.py` | `StorageClient` over S3/Tigris (`build()` the private bucket, `build_public()` the public one); conditional writes via ETags |
| `clients/annotations.py` | `AnnotationStore`: draft/published/history/images keys in the bucket |
| `clients/forecasts.py` | `ForecastStore`: map runs under `forecasts/` in the public bucket (manifests, frames, `latest.json`, retention, Cache-Control) |
| `config/forecast.yaml` (in `python/`) | The single source of truth: every model (name, source, region, leads, upstream field per standard variable, map layers), the standard variables archived, and the map's layers (derivation, scale, value encoding) |
| `models/uw_wrf/` | UW WRF: throttled and retrying async image download and run detection (`image_client.py`), fitting the pixel → WRF Lambert transforms (`georegistration`), annotation document schema |
| `raster.py` | A grid's footprint and int16 value codes, shared by the archive and the map |
| `logging.py` | `get_logger`, `configure_logging`, `log_duration` |
| `migrations/` (in `python/`) | One-off storage migrations run by hand (`just py-migrate <name>`); see its README |

## Python conventions

Match the surrounding code. Specifically:

- Python 3.12+, full type hints, `X | None` not `Optional`, `collections.abc` for
  abstract types, `Self` where it fits.
- Data types are `attrs` `@define` classes, serialized with `cattrs` converters
  (see `georegistration_document.converter`). Don't introduce pydantic or
  dataclasses.
- Google-style docstrings with `Args:` / `Returns:` / `Attributes:` on public
  functions and classes. Module docstrings say what the module is for.
- Comments explain *why* (constraints, non-obvious choices), not what.
- Logging: `logger = get_logger(__name__)` at module top; %-style args
  (`logger.info("exported %d layers", n)`), not f-strings. No `print` outside CLI
  output. Wrap slow steps in `log_duration`.
- Lines up to ~120 characters. No formatter is configured; don't mass-reformat.
- CLI errors raise `click.ClickException`. CLI modules import heavy dependencies
  inside functions so `upslope --help` stays fast.

## Backend invariants (don't break these)

- **Async server, blocking libraries.** boto3, rasterio, httpx-sync and PIL work
  is blocking: call it through `asyncio.to_thread` from async code, as
  `annotation_service.py` and `server/jobs.py` do.
- **One server, one sync.** Annotation edits are serialized by an in-process
  `asyncio.Lock` in the server. Model runs are synced by a separate process
  (`upslope sync-loop`, the `sync` Fly process group) that shares only the
  buckets with the server: it's the one writer of `archive/` (private bucket) and
  `forecasts/` (public bucket). Exactly one of each runs (`--ha=false`): two syncs
  would race on indexes and manifests. Don't add designs that assume multiple
  syncs. The stations loop (`upslope stations-loop`) is likewise the one writer of
  `observations/` (private bucket); both run on the sync machine under `upslope loops`.
- **Upstream data is read once.** A gridded run is read from its source only to
  archive it; its map frames are drawn from the archived copy, never from the
  upstream again.
- **The sync is async; heavy work goes to worker processes, blocking I/O to
  threads.** Archiving a run and drawing frames run in a spawned process pool
  (`sync/workers.py`): what they're given and return must pickle, and should be
  paths and small values, not arrays. Upstream checks and storage calls run in
  threads, models concurrently (guard shared caches; avoid
  `warnings.catch_warnings`, which isn't thread-safe). Every upstream request
  needs a timeout.
- **Conditional writes.** Draft saves use ETag `If-Match` / `If-None-Match` so a
  concurrent writer is never silently overwritten. Every draft change increments
  `revision`; the admin API exposes it as the `ETag` and honours `If-Match`.
- **Append-only history.** `georegistration/history/*` and
  `georegistration/images/*` are never changed or deleted.
- **Admin errors.** Raise `NotFound`, `Invalid`, `Conflict` or `UpstreamError`
  from the service; `server/admin.py` turns them into 404/422/412/502. These are
  deliberately not logged as server errors.
- **Two buckets.** Browsers read the public bucket (`PUBLIC_BUCKET_NAME`)
  directly, so only `forecasts/` (through `ForecastStore`) is ever written to it;
  annotations and anything else stay in the private bucket (`BUCKET_NAME`).
  Frames are named by their content and cached for good: never overwrite a
  frame's key with different bytes. JSON files there are `no-cache`.
- **Production never reads `dev/georegistration/`.** It's for tests and the
  local stack only. Commands read storage unless given `--snapshot`.
- **Config at startup.** `create_app`'s lifespan builds storage eagerly so
  missing credentials fail at boot, not on first request.

## Testing

- Tests live in `python/tests/`, one file per module/area. Add or update tests
  with every behavior change; a bug fix gets a test that fails without it.
- Use the `memory_storage` fixture (`tests/conftest.py`), an in-memory S3 with
  real conditional-write semantics, instead of mocking boto3.
- Server tests: `create_app(storage=memory_storage, webapp_dist=tmp_path,
  admin_token="secret")` with `litestar.testing.TestClient`; pass `public_storage=public_storage` (a second
  in-memory bucket) to keep forecasts apart from annotations.
- Tests must not touch the network or real credentials. Load fixtures from
  `DEV_GEOREGISTRATION`.

## Docs and commits

- Changing a CLI command, an admin route, the storage layout or the manifest
  format? Update `python/README.md` in the same change. Webapp routes and
  behavior go in `webapp/README.md`.
- Commit messages: imperative, sentence case, describing the change
  (e.g. "Add conditional writes and key listing to StorageClient"). One logical
  change per commit. Only commit or push when asked.

## Secrets and safety

- Secrets live in the repo-root `.env.local` (gitignored). Never read it into
  output, commit it, or copy values into code, tests or docs. New settings go in
  `.env.example` with a comment and an empty value.
- Credentials in `compose.yaml` are local-only MinIO values; keep it that way.
- Don't write to the production bucket or deploy without explicit instruction.

## Webapp (secondary)

Vue 3 + TypeScript + Vite. Typecheck with `just web-typecheck`. The annotation
store treats the server's response as the source of truth: every change is a
request and the returned document replaces local state. Keep it that way rather
than adding client-side edits.

## Style rules (Upslope)

See `webapp/STYLE.md`.

- All colors come from CSS variables in `webapp/src/styles/tokens.css` (`--up-*`). Never hard-code hex/rgb/hsl/oklch in components, SCSS partials or chart configs.
- Only typeface: Geist via `var(--up-font)`. No monospace fonts anywhere; use `font-variant-numeric: tabular-nums` (class `.tnum`) for aligned numbers.
- Chart series colors come from `modelColor(model)` in `webapp/src/theme/charts.ts`, keyed by model id, never by index.
- Map colormaps and legends come from the sync's scales (`python/upslope/sync/scales.py`, design ramps in OKLCH); status UI from `statusColor(level)` or Bootstrap's contextual classes, which `bootstrap-theme.scss` maps onto the status tokens.
- Prefer stock Bootstrap components; theme them via the `--bs-*` mapping in `webapp/src/styles/bootstrap-theme.scss` rather than per-component overrides.
- Every UI change must look right in both `data-bs-theme="dark"` and `"light"`.
- New color needs? Add a token to `tokens.css` (both themes) and document it in `webapp/STYLE.md` first.
- `just web-lint` (run by `just test` and CI) enforces the color and font rules.
