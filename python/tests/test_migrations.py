"""Migration 003: deleting the exporter's old-format runs and files."""

import json
from datetime import UTC, datetime, timedelta

from migrations.m003_pmtiles_frames import migrate
from tests.test_server import CONFIG
from upslope.clients.forecasts import ForecastStore
from upslope.sync.manifest import RunPointer

LATEST = datetime(2026, 11, 8, 0, tzinfo=UTC)
OLDER = LATEST - timedelta(hours=12)
MODEL = "uwwrf_4km"


def manifest(initialized: datetime, frames: list[dict]) -> bytes:
    return json.dumps({
        "model": MODEL, "name": "UW WRF 4km", "initialized": initialized.isoformat(), "registration_revision": 1,
        "updated_at": initialized.isoformat(), "layers": [{"id": "surface-temp", "frames": frames}],
    }).encode()


def put(storage, key: str, data: bytes = b"x") -> None:
    storage.put_bytes(key, data, "application/octet-stream")


def old_run(storage, initialized: datetime) -> str:
    prefix = ForecastStore(storage).run_prefix(MODEL, initialized)
    put(storage, f"{prefix}/surface-temp/a.webp")
    put(storage, f"{prefix}/surface-temp/a.values.tif")
    put(storage, f"{prefix}/manifest.json", manifest(initialized, [{"hour": 0, "path": "surface-temp/a.webp"}]))
    return prefix


def test_deletes_old_runs_and_files_but_leaves_the_newest_to_the_sync(memory_storage, public_storage) -> None:
    store = ForecastStore(public_storage)
    older = old_run(public_storage, OLDER)
    latest = old_run(public_storage, LATEST)
    store.write_latest(RunPointer(MODEL, LATEST, "2026/11/08/0000Z", LATEST))
    put(public_storage, f"forecasts/{MODEL}/in-progress.json")
    put(public_storage, "forecasts/export-status.json")
    put(memory_storage, "archive/status.json")

    assert migrate(store, memory_storage, CONFIG, dry_run=True).runs == 1
    assert f"{older}/manifest.json" in public_storage.objects  # a dry run changes nothing

    summary = migrate(store, memory_storage, CONFIG)
    assert summary.runs == 1 and summary.skipped_followed == 1 and summary.counts["old status files deleted"] == 3
    assert not any(key.startswith(older) for key in public_storage.objects)
    assert f"{latest}/manifest.json" in public_storage.objects  # the sync is about to redraw it
    assert "forecasts/export-status.json" not in public_storage.objects and "archive/status.json" not in memory_storage.objects

    # the sync redraws the newest run: its manifest is new, so the exporter's files beside it go
    put(public_storage, f"{latest}/surface-temp/b.pmtiles")
    put(public_storage, f"{latest}/manifest.json", manifest(LATEST, [{"hour": 0, "tiles": "surface-temp/b.pmtiles", "values": None}]))
    summary = migrate(store, memory_storage, CONFIG)
    assert summary.counts["old files deleted"] == 2
    assert sorted(key for key in public_storage.objects if key.startswith(latest)) == [f"{latest}/manifest.json", f"{latest}/surface-temp/b.pmtiles"]
    assert migrate(store, memory_storage, CONFIG).runs == 0  # nothing left to do
