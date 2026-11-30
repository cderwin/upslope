"""Map forecasts in storage: the forecasts/ layout, pointers, listing and retention."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from upslope.clients.forecasts import IMMUTABLE_CACHE_CONTROL, ForecastStore, parse_run_path
from upslope.sync.manifest import Frame, RunLayer, RunManifest, RunPointer, run_path, tiles_name

MODEL = "uwwrf_4km"
INITIALIZED = datetime(2026, 10, 29, 0, tzinfo=UTC)
NOW = datetime(2026, 10, 29, 6, tzinfo=UTC)
DIGEST = "0123456789abcdef"


def manifest(initialized: datetime = INITIALIZED, hours: list[int] | None = None) -> RunManifest:
    hours = [0, 3] if hours is None else hours
    frames = [Frame(h, initialized + timedelta(hours=h), f"surface-temp/{tiles_name(initialized + timedelta(hours=h), DIGEST)}") for h in hours]
    layer = RunLayer("surface-temp", "Surface temperature", "f1", [0, 3], (-126.0, 44.0, -116.0, 49.0), 0, 6, [(0.0, 0.0)] * 4, frames, "washington")
    return RunManifest(MODEL, "UW WRF 4km", initialized, 3, NOW, [layer])


def export(store: ForecastStore, tmp_path: Path, run: RunManifest) -> None:
    tiles = tmp_path / "frame.pmtiles"
    tiles.write_bytes(b"tiles")
    for layer in run.layers:
        for frame in layer.frames:
            store.upload_file(run.model, run.initialized, frame.tiles, tiles, "application/vnd.pmtiles")
    store.write_manifest(run)


@pytest.fixture
def store(memory_storage) -> ForecastStore:
    return ForecastStore(memory_storage)


def test_layout_matches_open_meteo_style(store: ForecastStore, memory_storage, tmp_path: Path) -> None:
    export(store, tmp_path, manifest())
    store.write_latest(RunPointer.to(manifest(), NOW))
    assert sorted(memory_storage.objects) == [
        "forecasts/uwwrf_4km/2026/10/29/0000Z/manifest.json",
        "forecasts/uwwrf_4km/2026/10/29/0000Z/surface-temp/2026-10-29T0000-0123456789abcdef.pmtiles",
        "forecasts/uwwrf_4km/2026/10/29/0000Z/surface-temp/2026-10-29T0300-0123456789abcdef.pmtiles",
        "forecasts/uwwrf_4km/latest.json",
    ]
    assert memory_storage.objects["forecasts/uwwrf_4km/2026/10/29/0000Z/surface-temp/2026-10-29T0300-0123456789abcdef.pmtiles"][1] == "application/vnd.pmtiles"
    # browsers read the bucket directly: frames are cached for good, the JSON files revalidated
    assert {key: memory_storage.cache_control[key] for key in memory_storage.objects} == {
        "forecasts/uwwrf_4km/2026/10/29/0000Z/manifest.json": "no-cache",
        "forecasts/uwwrf_4km/2026/10/29/0000Z/surface-temp/2026-10-29T0000-0123456789abcdef.pmtiles": IMMUTABLE_CACHE_CONTROL,
        "forecasts/uwwrf_4km/2026/10/29/0000Z/surface-temp/2026-10-29T0300-0123456789abcdef.pmtiles": IMMUTABLE_CACHE_CONTROL,
        "forecasts/uwwrf_4km/latest.json": "no-cache",
    }


def test_manifest_and_pointer_round_trip(store: ForecastStore, tmp_path: Path) -> None:
    run = manifest()
    export(store, tmp_path, run)
    assert store.read_manifest(MODEL, INITIALIZED) == run
    assert store.read_manifest(MODEL, INITIALIZED - timedelta(hours=12)) is None

    assert store.read_latest(MODEL) is None
    store.write_latest(RunPointer.to(run, NOW))
    assert store.read_latest(MODEL) == RunPointer(MODEL, INITIALIZED, "2026/10/29/0000Z", NOW)


def test_manifest_json_shape(store: ForecastStore, memory_storage, tmp_path: Path) -> None:
    """The webapp reads this format (webapp/src/forecast/types.ts)."""
    import json

    export(store, tmp_path, manifest())
    data = json.loads(memory_storage.objects["forecasts/uwwrf_4km/2026/10/29/0000Z/manifest.json"][0])
    assert data["model"] == MODEL and data["initialized"] == "2026-10-29T00:00:00+00:00"
    assert data["attribution"] is None
    layer = data["layers"][0]
    assert {"id", "name", "maptype", "fingerprint", "hours", "bounds", "minzoom", "maxzoom", "extent", "frames", "legend", "values"} <= layer.keys()
    assert layer["bounds"] == [-126.0, 44.0, -116.0, 49.0] and (layer["minzoom"], layer["maxzoom"]) == (0, 6)
    assert layer["frames"][1] == {
        "hour": 3, "valid": "2026-10-29T03:00:00+00:00", "tiles": "surface-temp/2026-10-29T0300-0123456789abcdef.pmtiles", "values": None,
    }


def test_run_paths() -> None:
    assert run_path(datetime(2026, 1, 2, 12, tzinfo=UTC)) == "2026/01/02/1200Z"
    assert parse_run_path("2026/01/02/1200Z") == datetime(2026, 1, 2, 12, tzinfo=UTC)
    for path in ("2026/01/02", "2026/01/02/1200", "2026/13/02/1200Z", "latest.json", "x/2026/01/02/1200Z"):
        assert parse_run_path(path) is None


def test_list_runs_newest_first(store: ForecastStore, tmp_path: Path) -> None:
    older = INITIALIZED - timedelta(hours=12)
    export(store, tmp_path, manifest(older))
    export(store, tmp_path, manifest(INITIALIZED))
    store.write_latest(RunPointer.to(manifest(), NOW))
    # frames without a manifest (an export in progress or interrupted) aren't a run
    store.upload_file(MODEL, INITIALIZED + timedelta(hours=12), "surface-temp/x.pmtiles", tmp_path / "frame.pmtiles", "application/vnd.pmtiles")
    assert store.list_runs(MODEL) == [INITIALIZED, older]
    assert store.list_runs("other") == []


def test_prune_keeps_the_newest_runs(store: ForecastStore, memory_storage, tmp_path: Path) -> None:
    runs = [INITIALIZED - timedelta(hours=12 * i) for i in range(10)]
    for run in runs:
        export(store, tmp_path, manifest(run))
    store.write_latest(RunPointer.to(manifest(), NOW))

    deleted = store.prune(MODEL, keep_runs=4)
    assert deleted == sorted(runs[4:])
    assert store.list_runs(MODEL) == runs[:4]
    assert "forecasts/uwwrf_4km/latest.json" in memory_storage.objects
    assert not any(run_path(run) in key for run in deleted for key in memory_storage.objects)


def test_prune_keeps_protected_runs(store: ForecastStore, tmp_path: Path) -> None:
    """`latest.json`'s run is kept even if newer runs (drawn, but not yet pointed at) outnumber it."""
    runs = [INITIALIZED - timedelta(hours=12 * i) for i in range(3)]
    for run in runs:
        export(store, tmp_path, manifest(run))
    assert store.prune(MODEL, keep_runs=1, keep={runs[2]}) == [runs[1]]
    assert store.list_runs(MODEL) == [runs[0], runs[2]]


def test_prune_leaves_other_models(store: ForecastStore, memory_storage, tmp_path: Path) -> None:
    old = INITIALIZED - timedelta(days=30)
    other = manifest(old)
    other.model = "uwwrf_4km2"
    export(store, tmp_path, other)
    export(store, tmp_path, manifest())
    store.prune(MODEL, keep_runs=1)
    assert store.list_runs("uwwrf_4km2") == [old]
