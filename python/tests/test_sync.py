"""The sync: archiving complete runs, drawing the newest one's map, UW WRF images, and the loop's status."""

import asyncio
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import attrs
import numpy as np
import pytest
from affine import Affine
from PIL import Image
from pyproj import CRS

from upslope.archive.cache import download_prefix
from upslope.archive.conversions import MissingField, UpstreamField
from upslope.archive.grid import RegionGrid
from upslope.archive.run import archive_run
from upslope.archive.store import ArchiveStore
from upslope.cli import DEV_GEOREGISTRATION
from upslope.clients.annotations import AnnotationStore, read_snapshot
from upslope.clients.forecasts import INDEX, STATUS, ForecastStore
from upslope.config import (
    ChunkShape,
    Defaults,
    DynamicalSourceConfig,
    ForecastConfig,
    HourRange,
    Layer,
    MapConfig,
    MapLayerConfig,
    Model,
    OpenMeteoSourceConfig,
    ShardShape,
    SourceField,
    UwWrfSourceConfig,
    ValueQuantization,
    Variable,
)
from upslope.sync.driver import SyncDriver
from upslope.sync.frames import ArchivedRun, field_at
from upslope.sync.loop import SyncLoop
from upslope.sync.manifest import RunManifest

RUN = datetime(2026, 11, 8, 0, tzinfo=UTC)
NOW = RUN + timedelta(hours=5)
REGION = (-126.0, 44.0, -116.0, 49.0)

VARIABLES = [
    Variable("temperature_2m", "Temperature", "degC", ValueQuantization(0.05, -80, 60)),
    Variable("precipitation", "Precipitation", "mm", ValueQuantization(0.01, 0, 300), kind="sum"),
]
LAYERS = [
    Layer("surface-temp", "Surface temperature", "Temperature", ("temperature_2m",), scale="temperature_f",
          values=ValueQuantization(0.1, -80, 140)),
    Layer("3-hour-precip", "3-hour precipitation", "Precipitation", ("precipitation",), "sum", 3, "precip_in",
          ValueQuantization(0.001, 0, 20)),
    Layer("accumulated-precip", "Accumulated precipitation", "Precipitation", ("precipitation",), "accumulated",
          scale="precip_in", values=ValueQuantization(0.001, 0, 20)),
]
UW_LAYER = MapLayerConfig("surface-temp", HourRange(last=3), "https://uw.example/{init:%Y%m%d%H}/tsfc.{hour:02d}.gif", "washington")


@pytest.fixture(autouse=True)
def shallow_tiles(monkeypatch) -> None:
    """Draw tests' coarse grids only a few zooms deep: the pyramid itself is tested in test_tiles.py."""
    monkeypatch.setattr("upslope.sync.tiles.MIN_FIELD_ZOOM", 3)


def gridded(model_id: str = "test", source=None, keep_runs: int = 3, layers=("surface-temp", "3-hour-precip", "accumulated-precip"), **kwargs) -> Model:
    return Model(
        id=model_id,
        name="Test",
        source=source or DynamicalSourceConfig("test-dataset"),
        start_times=[0, 6, 12, 18],
        keep_runs=keep_runs,
        region=REGION,
        leads=[HourRange(last=6, step=3)],
        variables={
            "temperature_2m": SourceField(("temperature_2m",)),
            "precipitation": SourceField(("total_precipitation_run_total_surface",), "run_total"),
        },
        map=MapConfig([MapLayerConfig(layer) for layer in layers]) if layers else None,
        **kwargs,
    )


def config(*models: Model, layers: list[Layer] = LAYERS) -> ForecastConfig:
    return ForecastConfig(Defaults(REGION, chunks=ChunkShape(2, 4, 4), shards=ShardShape(8, 8)), VARIABLES, layers, list(models))


def field(leads: list[float], per_lead: list[float], units: str, shape: tuple[int, int]) -> UpstreamField:
    values = np.broadcast_to(np.array(per_lead, dtype=np.float32)[:, None, None], (len(leads), *shape)).copy()
    return UpstreamField(np.array(leads, dtype=np.float64), values, units)


class FakeReader:
    def __init__(self, fields: dict[str, UpstreamField]) -> None:
        self.grid = RegionGrid(CRS.from_epsg(4326).to_wkt(), Affine(0.5, 0, -126.0, 0, -0.5, 49.0), (10, 20))
        self.fields = fields

    def read(self, name: str) -> UpstreamField:
        if name not in self.fields:
            raise MissingField(name)
        return self.fields[name]

    def close(self) -> None:
        pass


class FakeSource:
    """Runs at the given times are complete; each has a temperature (its hour, then 1, 2 °C) and a precipitation
    total that reaches 1 mm at hour 3 and 3 mm at hour 6."""

    def __init__(self, complete: set[datetime]) -> None:
        self.complete = complete
        self.opened: list[datetime] = []
        self.ended = 0

    def is_complete(self, model: Model, initialized: datetime) -> bool:
        return initialized in self.complete

    def open_run(self, model: Model, initialized: datetime) -> FakeReader:
        self.opened.append(initialized)
        shape = (10, 20)
        return FakeReader({
            "temperature_2m": field([0, 3, 6], [initialized.hour, 1, 2], "degree_Celsius", shape),
            "total_precipitation_run_total_surface": field([0, 3, 6], [0, 1, 3], "kg m-2", shape),
        })

    def end_check(self) -> None:
        self.ended += 1


def make_driver(storage, public, cfg: ForecastConfig, sources: dict, now: datetime = NOW, **kwargs) -> SyncDriver:
    def archive_with_fakes(config, model_id, initialized, folder, archived_at):
        model = config.model(model_id)
        return archive_run(config, model, sources[model.source.kind], initialized, folder, archived_at)

    return SyncDriver(
        config=cfg, sources=sources, archive=ArchiveStore(storage), forecasts=ForecastStore(public),
        executor=ThreadPoolExecutor(4), archive_run=archive_with_fakes, now=lambda: now, **kwargs,
    )


def manifest(public, model: str, initialized: datetime) -> RunManifest:
    return ForecastStore(public).read_manifest(model, initialized)


def runs(hours: int) -> list[datetime]:
    return [RUN - timedelta(hours=6 * i) for i in range(hours)]


# --- gridded models


def test_archives_complete_runs_and_draws_the_newest(memory_storage, public_storage) -> None:
    kept = runs(6)
    source = FakeSource(set(kept[1:]))  # the newest is still running
    driver = make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": source})

    status = asyncio.run(driver.run())[0]
    assert status.state == "ok" and status.archived == ["2026-11-07 18Z", "2026-11-07 12Z"]  # runs_per_check: 2
    assert status.drawn == "2026-11-07 18Z" and status.frames == 3 + 2 + 3
    index = driver.archive.read_index("test")
    assert [run.init_time for run in index.runs] == kept[1:3]

    drawn = manifest(public_storage, "test", kept[1])
    assert drawn.name == "Test" and drawn.registration_revision is None
    temp, precip, accumulated = drawn.layers
    assert (temp.id, temp.hours, [f.hour for f in temp.frames]) == ("surface-temp", [0, 3, 6], [0, 3, 6])
    assert [f.hour for f in precip.frames] == [3, 6]  # a 3-hour sum starts at hour 3
    assert temp.legend.units == "°F" and temp.values.scale == 0.1 and temp.values.zoom == 1  # 0.5° cells
    assert temp.minzoom == 0 and temp.maxzoom == 3 and temp.bounds[0] <= -126 and len(temp.extent) == 64
    assert all(frame.tiles.endswith(".pmtiles") and frame.values.endswith(".values.pmtiles") for frame in temp.frames)
    for frame in temp.frames:
        key = f"forecasts/test/2026/11/07/1800Z/{frame.tiles}"
        assert public_storage.objects[key][0][:7] == b"PMTiles" and public_storage.objects[key][1] == "application/vnd.pmtiles"
    latest = ForecastStore(public_storage).read_latest("test")
    assert latest.initialized == kept[1]
    assert json.loads(public_storage.objects[INDEX][0])["models"][0]["runs"] == ["2026-11-07T18:00:00+00:00"]
    # nothing in the private bucket but the archive; nothing in the public one but the map
    assert all(key.startswith("archive/") for key in memory_storage.objects)
    assert all(key.startswith("forecasts/") for key in public_storage.objects)

    status = asyncio.run(driver.run())[0]  # the backlog: one more archived, nothing to draw
    assert status.archived == ["2026-11-07 06Z"] and status.drawn is None
    assert asyncio.run(driver.run())[0].archived == []

    source.complete.add(kept[0])  # the newest run completes: archived, drawn, and the oldest kept is removed
    status = asyncio.run(driver.run())[0]
    assert status.archived == ["2026-11-08 00Z"] and status.drawn == "2026-11-08 00Z"
    assert [run.init_time for run in driver.archive.read_index("test").runs] == kept[:3]
    assert ForecastStore(public_storage).read_latest("test").initialized == kept[0]
    assert ForecastStore(public_storage).list_runs("test") == [kept[0], kept[1]]


def test_drawn_values_follow_the_layers_derivations(memory_storage, public_storage, tmp_path: Path) -> None:
    """The archived run drawn into frames: the 3-hour sum and running total come from interval amounts."""
    driver = make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": FakeSource({RUN})})
    asyncio.run(driver.run())
    download_prefix(memory_storage, ArchiveStore.run_prefix("test", RUN), tmp_path / "run.zarr")
    run = ArchivedRun(tmp_path / "run.zarr")
    layers = {layer.id: layer for layer in driver.config.map_layers(driver.config.models[0])}
    np.testing.assert_allclose(field_at(run, layers["surface-temp"], 3), 1, atol=0.03)
    np.testing.assert_allclose(field_at(run, layers["3-hour-precip"], 6), 2, atol=0.01)  # 3 mm total - 1 mm at hour 3
    np.testing.assert_allclose(field_at(run, layers["accumulated-precip"], 6), 3, atol=0.02)
    assert np.isnan(field_at(run, layers["accumulated-precip"], 0)).all()  # nothing has fallen at hour 0


def test_a_map_change_redraws_without_archiving_again(memory_storage, public_storage) -> None:
    driver = make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": FakeSource({RUN})})
    asyncio.run(driver.run())
    before = manifest(public_storage, "test", RUN)

    recolored = [attrs.evolve(LAYERS[0], values=ValueQuantization(0.5, -80, 140)), *LAYERS[1:]]
    source = FakeSource({RUN})
    driver = make_driver(memory_storage, public_storage, config(gridded(), layers=recolored), {"dynamical": source})
    status = asyncio.run(driver.run())[0]
    assert status.archived == [] and source.opened == []  # read back from the archive, not upstream
    assert status.drawn == "2026-11-08 00Z"
    after = manifest(public_storage, "test", RUN)
    assert after.layers[0].values.scale == 0.5 and after.layers[0].fingerprint != before.layers[0].fingerprint
    assert after.layers[1].fingerprint == before.layers[1].fingerprint
    assert asyncio.run(driver.run())[0].drawn is None  # up to date now


def test_archives_and_draws_again_when_forced_or_the_archive_changes(memory_storage, public_storage) -> None:
    asyncio.run(make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": FakeSource({RUN})}).run())
    rechunked = gridded(chunks=ChunkShape(leads=4))
    driver = make_driver(memory_storage, public_storage, config(rechunked), {"dynamical": FakeSource({RUN})})
    status = asyncio.run(driver.run())[0]
    assert status.archived == ["2026-11-08 00Z"] and status.drawn == "2026-11-08 00Z"  # the archive is part of the map
    assert asyncio.run(driver.run())[0].archived == []
    status = asyncio.run(driver.run(force=True))[0]
    assert status.archived == ["2026-11-08 00Z"] and status.drawn == "2026-11-08 00Z"


def test_a_model_off_the_map_is_only_archived(memory_storage, public_storage) -> None:
    driver = make_driver(memory_storage, public_storage, config(gridded(layers=())), {"dynamical": FakeSource({RUN})})
    status = asyncio.run(driver.run())[0]
    assert status.archived == ["2026-11-08 00Z"] and status.drawn is None
    assert not public_storage.objects


def test_a_failing_model_is_confined(memory_storage, public_storage) -> None:
    class Broken(FakeSource):
        def is_complete(self, model, initialized):
            raise RuntimeError("upstream down")

    good, bad = gridded(), gridded("bad", OpenMeteoSourceConfig("d"))
    sources = {"dynamical": FakeSource({RUN}), "openmeteo": Broken(set())}
    statuses = {s.id: s for s in asyncio.run(make_driver(memory_storage, public_storage, config(good, bad), sources).run())}
    assert statuses["test"].state == "ok" and statuses["test"].drawn
    assert statuses["bad"].state == "failed" and "upstream down" in statuses["bad"].error
    assert sources["openmeteo"].ended == 1


# --- UW WRF models


def gif(color_index: int) -> bytes:
    image = Image.new("P", (120, 90), color_index)
    image.putpalette([0, 0, 0, 200, 40, 40, 40, 200, 40] + [0] * (256 * 3 - 9))
    buffer = io.BytesIO()
    image.save(buffer, "GIF")
    return buffer.getvalue()


class FakeImages:
    def __init__(self, complete: datetime | None) -> None:
        self.complete = complete
        self.downloads: list[tuple[str, int]] = []

    async def latest_complete_run(self, model, layers, now=None):
        return self.complete

    async def download_image(self, layer, initialized, hour) -> bytes:
        self.downloads.append((layer.id, hour))
        return gif(1 + hour % 2)


def uw_model() -> Model:
    return Model("uwwrf_4km", "UW WRF 4km", UwWrfSourceConfig(), [0, 12], 2, map=MapConfig([UW_LAYER]))


def uw_driver(storage, public, images: FakeImages) -> SyncDriver:
    return make_driver(storage, public, config(uw_model()), {}, annotations=AnnotationStore(storage), images=images)


def test_uw_wrf_draws_its_newest_complete_run(memory_storage, public_storage) -> None:
    AnnotationStore(memory_storage).publish(read_snapshot(DEV_GEOREGISTRATION))
    images = FakeImages(RUN)
    status = asyncio.run(uw_driver(memory_storage, public_storage, images).run())[0]
    assert status.state == "ok" and status.drawn == "2026-11-08 00Z" and status.frames == 2
    assert sorted(images.downloads) == [("surface-temp", 0), ("surface-temp", 3)]
    drawn = manifest(public_storage, "uwwrf_4km", RUN)
    layer = drawn.layers[0]
    assert drawn.registration_revision is not None and layer.maptype == "washington"
    assert layer.legend is None and layer.values is None and all(frame.values is None for frame in layer.frames)
    # placed by the washington maptype's control points (the test image is the top-left corner of a real one)
    west, south, east, north = layer.bounds
    assert -135 < west < east < -110 and 40 < south < north < 55
    # up to date: nothing downloaded again
    images.downloads.clear()
    assert asyncio.run(uw_driver(memory_storage, public_storage, images).run())[0].drawn is None
    assert images.downloads == []


def test_uw_wrf_is_skipped_without_annotations(memory_storage, public_storage) -> None:
    status = asyncio.run(uw_driver(memory_storage, public_storage, FakeImages(RUN)).run())[0]
    assert status.state == "skipped" and "annotations" in status.error


# --- the loop


def test_loop_records_each_check(memory_storage, public_storage) -> None:
    driver = make_driver(memory_storage, public_storage, config(gridded(), gridded("other", layers=())), {"dynamical": FakeSource({RUN})})
    loop = SyncLoop(driver, now=lambda: NOW)
    status = asyncio.run(loop.run_check())
    assert status.state == "ok" and status.check == 1
    assert [(m.id, m.archived, m.drawn) for m in status.models] == [
        ("test", ["2026-11-08 00Z"], "2026-11-08 00Z"), ("other", ["2026-11-08 00Z"], None),
    ]
    assert status.next_check_at == NOW + timedelta(minutes=15)
    stored = json.loads(public_storage.objects[STATUS][0])
    assert stored["state"] == "ok" and stored["last_success_at"] is not None
    # checking some models keeps the others' last outcome
    status = asyncio.run(loop.run_check(models=["other"]))
    assert status.check == 2 and {m.id for m in status.models} == {"test", "other"}


@pytest.mark.parametrize("error", [RuntimeError("boom")])
def test_loop_survives_a_failing_check(memory_storage, public_storage, error) -> None:
    class Broken(SyncDriver):
        async def run(self, *args, **kwargs):
            raise error

    driver = make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": FakeSource({RUN})})
    broken = Broken(**{a.name: getattr(driver, a.name) for a in attrs.fields(SyncDriver) if a.init})
    loop = SyncLoop(broken, now=lambda: NOW)
    status = asyncio.run(loop.run_check())
    assert status.state == "failed" and "boom" in status.error and status.consecutive_failures == 1


def test_an_old_manifest_is_drawn_again(memory_storage, public_storage) -> None:
    """At deploy time the latest runs have the exporter's manifests: the sync redraws them in the new format."""
    store = ForecastStore(public_storage)
    old = {"model": "test", "name": "Test", "initialized": RUN.isoformat(), "registration_revision": None,
           "updated_at": RUN.isoformat(), "layers": [{"id": "surface-temp", "frames": [{"hour": 0, "path": "a.webp"}]}]}
    public_storage.put_bytes(f"{store.run_prefix('test', RUN)}/manifest.json", json.dumps(old).encode(), "application/json")
    public_storage.put_bytes("forecasts/test/latest.json", json.dumps(
        {"model": "test", "initialized": RUN.isoformat(), "path": "2026/11/08/0000Z", "updated_at": RUN.isoformat()}).encode(), "application/json")
    driver = make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": FakeSource({RUN})})
    status = asyncio.run(driver.run())[0]
    assert status.state == "ok" and status.drawn == "2026-11-08 00Z"
    assert manifest(public_storage, "test", RUN).layers[0].frames[0].tiles.endswith(".pmtiles")


def test_uw_wrf_leaves_out_layers_the_annotations_cant_place(memory_storage, public_storage) -> None:
    AnnotationStore(memory_storage).publish(read_snapshot(DEV_GEOREGISTRATION))
    unplaced = MapLayerConfig("longwave", HourRange(last=3), "https://uw.example/{init:%Y%m%d%H}/olr.{hour:02d}.gif", "nowhere")
    model = Model("uwwrf_4km", "UW WRF 4km", UwWrfSourceConfig(), [0, 12], 2, map=MapConfig([UW_LAYER, unplaced]))
    layers = [*LAYERS, Layer("longwave", "Longwave", "Clouds")]
    driver = make_driver(memory_storage, public_storage, config(model, layers=layers), {},
                         annotations=AnnotationStore(memory_storage), images=FakeImages(RUN))
    status = asyncio.run(driver.run())[0]
    assert status.state == "ok" and status.drawn == "2026-11-08 00Z"
    assert "longwave" in status.warnings[0] and "nowhere" in status.warnings[0]
    assert [layer.id for layer in manifest(public_storage, "uwwrf_4km", RUN).layers] == ["surface-temp"]


def test_a_dead_worker_pool_is_replaced(memory_storage, public_storage) -> None:
    """A worker killed for running out of memory breaks its pool for good; the next model gets a new one."""
    from concurrent.futures.process import BrokenProcessPool

    class Broken(ThreadPoolExecutor):
        def submit(self, *args, **kwargs):
            raise BrokenProcessPool("A child process terminated abruptly")

    started: list[ThreadPoolExecutor] = []

    def new_pool() -> ThreadPoolExecutor:
        started.append(ThreadPoolExecutor(2))
        return started[-1]

    driver = make_driver(memory_storage, public_storage, config(gridded()), {"dynamical": FakeSource({RUN})},
                         new_executor=new_pool)
    driver.executor = Broken(1)
    status = asyncio.run(driver.run())[0]
    assert status.state == "failed" and "BrokenProcessPool" in status.error
    assert driver.executor is started[0]  # replaced once
    assert asyncio.run(driver.run())[0].state == "ok"
