# Storage migrations

One-off scripts that convert the map forecasts already in the public bucket
when their format changes, so the webapp never has to read two formats.
They're run by hand, from a laptop (they aren't in the Docker image), never
by the sync, so they can't slow down or stall a sync check.

```sh
just py-migrate m003_pmtiles_frames --dry-run   # what would change
just py-migrate m003_pmtiles_frames             # asks before writing
```

`just py-migrate` loads `.env.local`, so a migration works on whichever bucket
`PUBLIC_BUCKET_NAME` names there. Point it at MinIO (`just up`) to rehearse.

## Sharing the bucket with the sync

The sync keeps running while a migration does, and draws each model's newest
run (rewriting its manifest). It never writes older runs again, only deletes
them beyond `keep_runs`. So:

- By default a migration changes only runs older than the model's latest
  run. The runs it skips are counted in its report; run it again a few hours
  later, once the sync has moved on, to finish them.
- `--include-followed` migrates the latest runs too. Only use it with the
  sync stopped (`fly scale count sync=0`, and `=1` afterwards).
- A run's manifest is rewritten (or its files deleted) only if it's unchanged
  since the migration read it (its ETag). A run the sync rewrote or pruned
  meanwhile is left alone and counted as changed; rerun to finish it.
- New files are uploaded before the manifest that lists them, and old ones
  deleted only after it's written, so a listed file is never missing.

Every migration skips what it has already done, so it's safe to rerun.

## Migrations

| Migration | Ships with | What it does |
| --- | --- | --- |
| `m003_pmtiles_frames` | Map frames as PMTiles, drawn by the sync | Deletes the exporter's old-format runs and files, and its status files |

### Running m003

The sync draws each model's newest run in the new format as it starts, and the
webapp reads only that format, so older runs just don't show until they're
replaced. After deploying:

1. Wait for the sync's first check to draw every model (`/fx/status` shows
   each model's latest run; its `sync` field shows the check).
2. `just py-migrate m003_pmtiles_frames --dry-run`, then without `--dry-run`.
   It deletes old-format runs older than each model's latest, the exporter's
   files beside redrawn runs, `in-progress.json`, `forecasts/export-status.json`
   and `archive/status.json`.
3. Rerun it if it reports latest runs it skipped (a model the sync hadn't
   redrawn yet).

Delete a migration once it has run against production; `common.py` stays for
the next one.
