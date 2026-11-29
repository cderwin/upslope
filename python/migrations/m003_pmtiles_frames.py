"""Migration 003: delete what the exporter wrote before frames became PMTiles drawn by the sync.

    just py-migrate m003_pmtiles_frames --dry-run
    just py-migrate m003_pmtiles_frames

The sync draws each model's newest run in the new format as it starts, replacing that run's manifest but leaving
the exporter's files beside it. This deletes, from the public bucket:

- every run whose manifest is still in the old format (its frames are WebP images), along with a `latest.json`
  pointing at one;
- in runs the sync has redrawn, the old files the new manifest doesn't list (WebP frames, GeoTIFF value and
  lookup files);
- each model's `in-progress.json`, and `forecasts/export-status.json`;

and from the private bucket `archive/status.json`, which the archiver wrote. The webapp reads only the new format,
so until this runs, older runs just don't show.

A model's newest run is left alone while its manifest is old (the sync is about to redraw it); rerun once the sync
has drawn every model. Each manifest is reread just before its run is deleted, and a run whose manifest changed
meanwhile is left alone, so it's safe with the sync running.
"""

import json

import click

from migrations.common import KeptRun, Summary, common_options, finish, kept_runs, migrate_runs, run_key, start
from upslope.clients.forecasts import MANIFEST, PREFIX, ForecastStore
from upslope.clients.storage import StorageClient
from upslope.config import ForecastConfig
from upslope.logging import get_logger

logger = get_logger(__name__)

OLD_EXPORT_STATUS = f"{PREFIX}/export-status.json"
OLD_ARCHIVE_STATUS = "archive/status.json"
OLD_IN_PROGRESS = "in-progress.json"


def is_old(manifest: dict) -> bool:
    """Whether a manifest is the exporter's: its frames have `path` (an image), not `tiles`."""
    return any("path" in frame for layer in manifest.get("layers", []) for frame in layer.get("frames", []))


def listed(manifest: dict) -> set[str]:
    """The files a new-format manifest lists, relative to its run's folder."""
    files = {MANIFEST}
    for layer in manifest.get("layers", []):
        for frame in layer.get("frames", []):
            files.update(path for path in (frame.get("tiles"), frame.get("values")) if path)
    return files


def migrate_run(store: ForecastStore, run: KeptRun, summary: Summary, dry_run: bool) -> None:
    prefix = f"{store.run_prefix(run.model.id, run.initialized)}/"
    keys = store.storage.list_keys(prefix)
    stored = store.storage.get_bytes(run_key(store, run, MANIFEST))
    if stored is None:
        return
    manifest = json.loads(stored.data)
    if is_old(manifest):
        doomed = keys
        summary.add("old runs deleted")
    else:
        files = listed(manifest)
        doomed = [key for key in keys if key.removeprefix(prefix) not in files]
        if not doomed:
            return
        summary.add("old files deleted", len(doomed))
    summary.runs += 1
    if dry_run:
        logger.info("%s: would delete %d objects", prefix, len(doomed))
        return
    # the manifest last, so an interrupted delete never leaves a listed run with missing frames
    doomed = sorted(doomed, key=lambda key: key.endswith(f"/{MANIFEST}"))
    again = store.storage.get_bytes(run_key(store, run, MANIFEST))
    if again is None or again.etag != stored.etag:
        logger.warning("%s changed meanwhile; left alone", prefix)
        summary.skipped_changed += 1
        return
    store.storage.delete_keys(doomed)
    if is_old(manifest):
        latest = store.read_latest(run.model.id)
        if latest is not None and latest.initialized == run.initialized:
            store.storage.delete_keys([f"{store.model_prefix(run.model.id)}/latest.json"])


def migrate(
    store: ForecastStore, private: StorageClient, config: ForecastConfig, model_ids=(), include_followed: bool = False,
    dry_run: bool = False,
) -> Summary:
    """Delete the old-format runs and files of the map's models (or some), and the old status files."""
    runs = kept_runs(store, config, model_ids)
    # a newest run whose manifest is new is the sync's already: its old files can go
    for i, run in enumerate(runs):
        stored = store.storage.get_bytes(run_key(store, run, MANIFEST)) if run.followed else None
        if stored is not None and not is_old(json.loads(stored.data)):
            runs[i] = KeptRun(run.model, run.initialized, followed=False)
    summary = migrate_runs(store, runs, lambda run, summary: migrate_run(store, run, summary, dry_run), include_followed)
    leftovers = [f"{store.model_prefix(model.id)}/{OLD_IN_PROGRESS}" for model in config.models] + [OLD_EXPORT_STATUS]
    existing = [key for key in leftovers if store.storage.get_bytes(key) is not None]
    archive_status = private.get_bytes(OLD_ARCHIVE_STATUS) is not None
    summary.add("old status files deleted", len(existing) + archive_status)
    if not dry_run:
        store.storage.delete_keys(existing)
        if archive_status:
            private.delete_keys([OLD_ARCHIVE_STATUS])
    return summary


@click.command()
@common_options
def main(config_path, model_ids, include_followed: bool, dry_run: bool, workers: int, yes: bool, verbose: bool) -> None:
    """Delete the exporter's old-format runs and files."""
    start(verbose, include_followed, dry_run, yes, "Delete old-format forecast runs and files")
    store = ForecastStore(StorageClient.build_public())
    finish(migrate(store, StorageClient.build(), ForecastConfig.load(config_path), model_ids, include_followed, dry_run))


if __name__ == "__main__":
    main()
