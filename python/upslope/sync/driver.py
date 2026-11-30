"""The sync: for each model, find its newest complete runs upstream, archive them, and draw the newest one's map.

A gridded model (dynamical.org, Open-Meteo) keeps its newest `keep_runs` complete runs in the archive. Each check
archives at most `runs_per_check` runs per model, newest first, so a new run is archived promptly and a backlog (a
new model, a config change, an outage) fills in over a few checks. A run archived under an older config (its
fingerprint differs) is archived again. The newest archived run is then drawn into map frames from the local copy
just written, so upstream data is read once for both point forecasts and the map.

A UW WRF model has nothing to archive: its newest run whose every layer is published is drawn from UW's images,
placed with the published georegistration annotations.

A run's map frames are uploaded, then its manifest, then `latest.json` points at it, and runs beyond `keep_runs`
are deleted. As each model's check finishes, its entry in `forecasts/index.json` is refreshed from its files in
storage, and the index is written if it changed; the server reads that one object.

The heavy steps (archiving a run, drawing a layer or an image) run in worker processes (`upslope.sync.workers`);
waiting on upstreams and storage happens in threads. Models run concurrently, a few at a time, and a model's
failure is confined to it.
"""

import asyncio
import tempfile
import time
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import Executor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from datetime import UTC, datetime
from pathlib import Path

import httpx
from attrs import define, field

from upslope.archive.cache import download_prefix
from upslope.archive.run import RunResult
from upslope.archive.sources.base import ArchiveSource
from upslope.archive.store import ArchiveIndex, ArchiveStore, run_key
from upslope.clients.annotations import AnnotationStore
from upslope.clients.forecasts import ForecastStore
from upslope.config import ForecastConfig, MapLayer, Model
from upslope.logging import get_logger, log_context, log_duration
from upslope.models.uw_wrf.georegistration import WRF_LAMBERT_CRS, Registration
from upslope.models.uw_wrf.georegistration_document import AnnotationDocument
from upslope.models.uw_wrf.image_client import ImageClient
from upslope.sync.frames import DrawnFrame, DrawnLayer, draw_gridded_layer, draw_image
from upslope.sync.manifest import (
    ForecastIndex,
    Frame,
    ModelIndex,
    ModelSyncStatus,
    RunLayer,
    RunManifest,
    RunPointer,
    ValueEncoding,
    content_digest,
    tiles_name,
    valid_time,
    values_name,
)
from upslope.sync.scales import SCALES
from upslope.sync.tiles import TileSet
from upslope.sync.workers import archive_in_worker

logger = get_logger(__name__)

# Models synced at once
MODEL_CONCURRENCY = 3
# Most time one model may take in a check. Its work in worker processes can't be stopped, so a model still busy
# when the next check starts is skipped until it finishes.
MODEL_TIMEOUT = 60 * 60.0
# Files uploaded at once while publishing a run's frames
UPLOAD_THREADS = 8
# UW WRF images downloaded at once per model (the image client's throttle also spaces requests out)
IMAGE_DOWNLOADS = 4
PMTILES_TYPE = "application/vnd.pmtiles"


def describe(error: BaseException) -> str:
    """A one-line description of an error, for logs and the status."""
    if isinstance(error, httpx.HTTPStatusError):
        return f"HTTP {error.response.status_code}"
    if isinstance(error, TimeoutError) and not str(error):
        return "timed out"
    return f"{error.__class__.__name__}: {error}" if str(error) else error.__class__.__name__


def run_name(initialized: datetime) -> str:
    return f"{initialized:%Y-%m-%d %HZ}"


def up_to_date(manifest: RunManifest | None, layers: list[MapLayer], revision: int | None) -> bool:
    """Whether a run's manifest is what the config (and, for UW WRF, the annotations) would draw now."""
    if manifest is None or manifest.registration_revision != revision:
        return False
    return [(layer.id, layer.fingerprint) for layer in manifest.layers] == [(layer.id, layer.fingerprint) for layer in layers]


@define
class Annotations:
    """The published georegistration annotations, and their fitted transforms, as read at the start of a check."""

    document: AnnotationDocument
    registration: Registration


@define
class SyncDriver:
    """Syncs every model's runs (see the module docstring).

    Attributes:
        config: The config.
        sources: Gridded sources by kind, for checking which runs are complete (workers open their own to read).
        archive: The archive, in the private bucket.
        forecasts: The map forecasts, in the public bucket.
        executor: Worker processes for archiving and drawing.
        annotations: The georegistration annotations, for UW WRF models.
        images: Client for UW's image server.
        concurrency: Models synced at once.
        model_timeout: Most seconds one model may take in a check; None for no limit.
        new_executor: Starts a replacement for `executor` once a worker has died (killed for running out of memory,
            say), which leaves a process pool unusable; None to keep the broken one.
        archive_run: Archives one run into a local store, on `executor` (picklable for worker processes; tests pass
            one that reads fake sources).
        now: Clock, for tests.
    """

    config: ForecastConfig
    sources: Mapping[str, ArchiveSource]
    archive: ArchiveStore
    forecasts: ForecastStore
    executor: Executor
    annotations: AnnotationStore | None = None
    images: ImageClient | None = None
    concurrency: int = MODEL_CONCURRENCY
    model_timeout: float | None = MODEL_TIMEOUT
    new_executor: Callable[[], Executor] | None = None
    archive_run: Callable[[ForecastConfig, str, datetime, Path, datetime], tuple[RunResult, Path]] = archive_in_worker
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    # models whose sync is still running (possibly from a check that timed out)
    _busy: set[str] = field(factory=set, init=False)
    # the last pool replaced, so models failing on it together replace it once
    _replaced: Executor | None = field(default=None, init=False)
    # the index as last read or written; models finish concurrently, so updates take the lock
    _index: ForecastIndex | None = field(default=None, init=False)
    _index_lock: asyncio.Lock = field(factory=asyncio.Lock, init=False)

    async def run(self, models: Collection[str] | None = None, force: bool = False) -> list[ModelSyncStatus]:
        """Run one check: sync each model (or some), a few at a time.

        Args:
            models: Ids of the models to check; None for all.
            force: Archive and draw each model's newest run again, even if it's up to date.

        Returns:
            Each model's outcome, in config order.
        """
        if models is not None and (unknown := sorted(set(models) - {model.id for model in self.config.models})):
            raise ValueError(f"unknown models {unknown}")
        selected = [model for model in self.config.models if models is None or model.id in models]
        annotations = await self._read_annotations() if any(not model.gridded for model in selected) else None
        await self._load_index()
        limit = asyncio.Semaphore(self.concurrency)

        async def one(model: Model) -> ModelSyncStatus:
            async with limit:
                with log_context(model.id):
                    return await self._sync(model, force, annotations)

        try:
            return list(await asyncio.gather(*(one(model) for model in selected)))
        finally:
            for source in self.sources.values():
                await asyncio.to_thread(source.end_check)

    async def _read_annotations(self) -> Annotations | str:
        """The published annotations, or why there are none (UW WRF models are then skipped)."""
        if self.annotations is None:
            return "no annotation store"
        try:
            document = await asyncio.to_thread(self.annotations.load_published)
            if document is None:
                logger.error("no georegistration annotations have been published; skipping UW WRF models")
                return "no georegistration annotations have been published"
            with log_duration(logger, f"fitted the georegistration (revision {document.revision})"):
                registration = await asyncio.to_thread(Registration.build, document)
            return Annotations(document, registration)
        except Exception as e:
            logger.exception("could not read the georegistration annotations")
            return f"could not read the annotations: {describe(e)}"

    async def _sync(self, model: Model, force: bool, annotations: Annotations | str | None) -> ModelSyncStatus:
        """Sync one model, turning whatever goes wrong into its status rather than raising."""
        status = ModelSyncStatus(model.id, "ok")
        if model.id in self._busy:
            logger.warning("still syncing from an earlier check; skipped")
            status.state, status.error = "skipped", "still syncing from an earlier check"
            return status
        start = time.monotonic()
        self._busy.add(model.id)
        task = asyncio.ensure_future(self._sync_model(model, force, annotations, status))
        task.add_done_callback(lambda _: self._busy.discard(model.id))
        try:
            await asyncio.wait_for(asyncio.shield(task), self.model_timeout)
        except TimeoutError:
            status.state = "failed"
            status.error = f"still syncing after {self.model_timeout:.0f}s; it finishes in the background"
            logger.error("%s", status.error)
        except Exception as e:
            status.state, status.error = "failed", describe(e)
            logger.exception("sync failed")
            if isinstance(e, BrokenProcessPool):
                self._replace_executor()
        status.seconds = round(time.monotonic() - start, 1)
        if status.state == "ok":
            logger.info(
                "synced in %.1fs: %d runs archived%s", status.seconds, len(status.archived),
                f", {status.drawn} drawn ({status.frames} frames)" if status.drawn else "",
            )
        if model.map is not None:
            await self.update_index(model)
        return status

    async def _sync_model(self, model: Model, force: bool, annotations: Annotations | str | None, status: ModelSyncStatus) -> None:
        with log_context(model.id), tempfile.TemporaryDirectory(prefix="upslope-sync-") as work:
            if model.gridded:
                await self._sync_gridded(model, force, status, Path(work))
            elif not isinstance(annotations, Annotations):
                status.state, status.error = "skipped", annotations or "no georegistration annotations"
            else:
                await self._sync_images(model, force, status, annotations, Path(work))

    def _replace_executor(self) -> None:
        """Swap a process pool whose worker died for a new one: a broken pool refuses every task until replaced, so
        every model after this one would fail too. Models already waiting on the old pool fail with it."""
        if self.new_executor is None or self.executor is self._replaced:
            return
        broken, self._replaced = self.executor, self.executor
        self.executor = self.new_executor()
        broken.shutdown(wait=False, cancel_futures=True)
        logger.warning("a worker process died; started a new pool")

    # --- gridded models

    async def _sync_gridded(self, model: Model, force: bool, status: ModelSyncStatus, work: Path) -> None:
        source = self.sources[model.source.kind]
        redraw = force
        index = await asyncio.to_thread(self.archive.read_index, model.id)
        fingerprint = self.config.archive_fingerprint(model)
        archived: dict[datetime, Path] = {}
        considered = 0
        for initialized in model.initializations(self.now()):
            if considered >= model.keep_runs or len(archived) >= self.config.defaults.runs_per_check:
                break
            existing = index.run(initialized)
            if existing is not None and existing.fingerprint == fingerprint and not force:
                considered += 1
                continue
            if not await asyncio.to_thread(source.is_complete, model, initialized):
                continue
            if existing is not None:
                # stop listing it before its objects are replaced
                index.runs.remove(existing)
                await asyncio.to_thread(self._write_archive_index, index)
            archived[initialized] = await self._archive(model, index, initialized, status, work)
            considered += 1
            force = False  # only the newest run is forced; older ones are archived again only if outdated
        await asyncio.to_thread(self._remove_strays, model, index)
        if model.map is not None and index.runs:
            newest = index.runs[0].init_time
            await self._draw_gridded(model, newest, archived.get(newest), redraw, status, work)

    async def _archive(self, model: Model, index: ArchiveIndex, initialized: datetime, status: ModelSyncStatus, work: Path) -> Path:
        loop = asyncio.get_running_loop()
        folder = work / "archive"
        with log_duration(logger, f"archived {run_name(initialized)}"):
            result, path = await loop.run_in_executor(
                self.executor, self.archive_run, self.config, model.id, initialized, folder, self.now()
            )
            result.bytes = await asyncio.to_thread(self.archive.upload_run, model.id, initialized, path)
        logger.info("archived %s: %d variables, %.1f MB", run_name(initialized), len(result.run.variables), result.bytes / 1e6)
        if result.missing:
            status.warnings.append(f"{run_name(initialized)}: no upstream data for {', '.join(result.missing)}")
        for variable_id, leads in result.dropped.items():
            status.warnings.append(f"{run_name(initialized)}: {variable_id} lead times {leads} aren't on the lead axis")
        if result.terrain_problem:
            status.warnings.append(f"{run_name(initialized)}: no terrain: {result.terrain_problem}")
        index.runs = sorted([*index.runs, result.run], key=lambda run: run.init_time, reverse=True)
        await asyncio.to_thread(self._prune_archive, model, index)
        status.archived.append(run_name(initialized))
        return path

    def _write_archive_index(self, index: ArchiveIndex) -> None:
        index.updated_at = self.now()
        self.archive.write_index(index)

    def _prune_archive(self, model: Model, index: ArchiveIndex) -> None:
        """List the new run and drop the oldest beyond `keep_runs`; they're deleted once the index stops listing them."""
        removed = index.runs[model.keep_runs:]
        index.runs = index.runs[:model.keep_runs]
        self._write_archive_index(index)
        for run in removed:
            logger.info("removing archived %s", run_name(run.init_time))
            self.archive.delete_run(model.id, run.init_time)

    def _remove_strays(self, model: Model, index: ArchiveIndex) -> None:
        """Delete archived runs the index doesn't list (left by an archive that stopped part way)."""
        for initialized in self.archive.list_run_folders(model.id):
            if index.run(initialized) is None:
                logger.info("removing unlisted archived run %s", run_name(initialized))
                self.archive.delete_run(model.id, initialized)

    async def _draw_gridded(self, model: Model, initialized: datetime, local: Path | None, force: bool, status: ModelSyncStatus, work: Path) -> None:
        """Draw a gridded model's run into map frames, unless the map already shows it as the config would draw it."""
        layers = self.config.map_layers(model)
        if not force and await self._map_current(model, initialized, layers, None):
            return
        if local is None:
            # archived in an earlier check: read it back from the archive
            local = work / "download" / run_key(initialized)
            with log_duration(logger, f"downloaded archived {run_name(initialized)}"):
                await asyncio.to_thread(download_prefix, self.archive.storage, ArchiveStore.run_prefix(model.id, initialized), local)
        loop = asyncio.get_running_loop()
        with log_duration(logger, f"drew {run_name(initialized)}"):
            drawn = await asyncio.gather(*(
                loop.run_in_executor(
                    self.executor, draw_gridded_layer, local, layer,
                    self.config.variable(layer.layer.variables[0]).units, work / "frames" / layer.id,
                )
                for layer in layers
            ))
        await self._publish(model, initialized, layers, list(drawn), None, status)

    async def _map_current(self, model: Model, initialized: datetime, layers: list[MapLayer], revision: int | None) -> bool:
        """Whether the map shows `initialized` (or a newer run) as the config would draw it now."""
        latest = await asyncio.to_thread(self.forecasts.read_latest, model.id)
        if latest is not None and latest.initialized > initialized:
            return True  # never draw over a newer run
        if latest is None or latest.initialized != initialized:
            return False
        try:
            manifest = await asyncio.to_thread(self.forecasts.read_manifest, model.id, initialized)
        except Exception as e:
            # an older format (the exporter's, say) is redrawn in the current one
            logger.info("%s's manifest can't be read (%s); drawing it again", run_name(initialized), describe(e))
            return False
        return up_to_date(manifest, layers, revision)

    # --- UW WRF models

    async def _sync_images(self, model: Model, force: bool, status: ModelSyncStatus, annotations: Annotations, work: Path) -> None:
        assert self.images is not None
        layers = self.config.map_layers(model)
        initialized = await self.images.latest_complete_run(model, layers, self.now())
        # a layer whose maptype has no annotations can't be placed: the others are drawn without it
        placed = annotations.registration.domain_transforms
        for layer in layers:
            if layer.maptype not in placed:
                status.warnings.append(f"{layer.id}: the published annotations have no maptype {layer.maptype!r}")
        layers = [layer for layer in layers if layer.maptype in placed]
        if not layers:
            raise ValueError("the published annotations place none of the model's layers")
        if initialized is None:
            logger.info("no complete run yet")
            return
        revision = annotations.document.revision
        if not force and await self._map_current(model, initialized, layers, revision):
            return
        with log_duration(logger, f"drew {run_name(initialized)}"):
            drawn = await asyncio.gather(*(self._draw_images(layer, initialized, annotations, work) for layer in layers))
        await self._publish(model, initialized, layers, list(drawn), revision, status)

    async def _draw_images(self, layer: MapLayer, initialized: datetime, annotations: Annotations, work: Path) -> DrawnLayer:
        """Download every hour of a UW WRF layer and draw each image's tiles."""
        assert self.images is not None and layer.maptype is not None
        transform = annotations.registration.domain_transforms.get(layer.maptype)
        if transform is None:
            raise ValueError(f"the published annotations have no maptype {layer.maptype!r} for {layer.id}")
        folder = work / "frames" / layer.id
        folder.mkdir(parents=True, exist_ok=True)
        loop = asyncio.get_running_loop()
        downloads = asyncio.Semaphore(IMAGE_DOWNLOADS)

        images = self.images

        async def one(hour: int) -> tuple[DrawnFrame, TileSet, list[tuple[float, float]]]:
            async with downloads:
                data = await images.download_image(layer, initialized, hour)
            image = folder / f"{hour:03d}.gif"
            await asyncio.to_thread(image.write_bytes, data)
            out = folder / f"{hour:03d}.pmtiles"
            tiles, extent = await loop.run_in_executor(self.executor, draw_image, image, WRF_LAMBERT_CRS, transform, out, f"{layer.id} +{hour}h")
            return DrawnFrame(hour, out), tiles, extent

        frames = await asyncio.gather(*(one(hour) for hour in layer.hours))
        _, tiles, extent = frames[0]
        return DrawnLayer(layer.id, tiles, extent, [frame for frame, _, _ in frames])

    # --- publishing a run's map

    async def _publish(
        self, model: Model, initialized: datetime, layers: list[MapLayer], drawn: list[DrawnLayer], revision: int | None,
        status: ModelSyncStatus,
    ) -> None:
        manifest = await asyncio.to_thread(self._upload, model, initialized, layers, drawn, revision)
        await asyncio.to_thread(self.forecasts.write_manifest, manifest)
        latest = await asyncio.to_thread(self.forecasts.read_latest, model.id)
        if latest is None or latest.initialized <= initialized:
            await asyncio.to_thread(self.forecasts.write_latest, RunPointer.to(manifest, self.now()))
            latest_run = initialized
        else:
            latest_run = latest.initialized
        await asyncio.to_thread(self.forecasts.prune, model.id, model.keep_runs, {latest_run})
        status.drawn = run_name(initialized)
        status.frames = sum(len(layer.frames) for layer in manifest.layers)

    def _upload(
        self, model: Model, initialized: datetime, layers: list[MapLayer], drawn: list[DrawnLayer], revision: int | None
    ) -> RunManifest:
        """Upload a run's frames, each named by its content, and return its manifest (blocking)."""

        def upload(layer_id: str, path: Path, name: Callable[[datetime, str], str], hour: int) -> str:
            relative = f"{layer_id}/{name(valid_time(initialized, hour), content_digest(path.read_bytes()))}"
            self.forecasts.upload_file(model.id, initialized, relative, path, PMTILES_TYPE)
            return relative

        run_layers = []
        with ThreadPoolExecutor(UPLOAD_THREADS) as pool:
            for layer, result in zip(layers, drawn, strict=True):
                definition = layer.layer
                frames = []
                for frame in result.frames:
                    tiles = pool.submit(upload, layer.id, frame.tiles, tiles_name, frame.hour)
                    values = pool.submit(upload, layer.id, frame.values, values_name, frame.hour) if frame.values else None
                    frames.append((frame.hour, tiles, values))
                run_layers.append(RunLayer(
                    id=layer.id,
                    name=layer.name,
                    fingerprint=layer.fingerprint,
                    hours=layer.hours,
                    bounds=result.tiles.bounds,
                    minzoom=result.tiles.minzoom,
                    maxzoom=result.tiles.maxzoom,
                    extent=result.extent,
                    frames=[
                        Frame(hour, valid_time(initialized, hour), tiles.result(), values.result() if values else None)
                        for hour, tiles, values in frames
                    ],
                    maptype=layer.maptype,
                    legend=SCALES[definition.scale].legend() if model.gridded and definition.scale else None,
                    values=(
                        ValueEncoding(definition.values.step, definition.values.offset, result.values_zoom)
                        if model.gridded and definition.values and result.values_zoom is not None else None
                    ),
                ))
        return RunManifest(model.id, model.name, initialized, revision, self.now(), run_layers, model.attribution)

    # --- the index

    async def _load_index(self) -> None:
        # read at the start of every check, so a write by anything else (e.g. `upslope sync`) is kept
        try:
            self._index = await asyncio.to_thread(self.forecasts.read_index)
        except Exception:
            logger.exception("could not read the index; it will be rewritten as models finish")
            self._index = None
            return
        # Models missing from the index (it's new, or so is the model) would be missing from /fx/status until their
        # check finishes, which can take a while; add what storage has for them first.
        index = self._index or ForecastIndex()
        missing = [model for model in self.config.map_models if index.model(model.id) is None]
        if not missing:
            return
        try:
            entries = await asyncio.gather(*(asyncio.to_thread(self.forecasts.read_model_index, m.id) for m in missing))
            updated = self._build_index({m.id: m for m in index.models} | {entry.id: entry for entry in entries})
            await asyncio.to_thread(self.forecasts.write_index, updated)
            self._index = updated
        except Exception:
            logger.exception("could not add models to the index; they'll be added as their checks finish")

    def _build_index(self, entries: Mapping[str, ModelIndex]) -> ForecastIndex:
        # in config order; models no longer on the map are dropped
        return ForecastIndex([entries[m.id] for m in self.config.map_models if m.id in entries], self.now())

    async def update_index(self, model: Model) -> bool:
        """Refresh a model's entry in `forecasts/index.json` from its files in storage, writing the index if it changed.

        Errors are logged, not raised: the entry is retried after the model's next check.

        Returns:
            Whether the index was written.
        """
        try:
            entry = await asyncio.to_thread(self.forecasts.read_model_index, model.id)
            async with self._index_lock:
                current = self._index or ForecastIndex()
                on_map = {m.id for m in self.config.map_models}
                stale = any(m.id not in on_map for m in current.models)
                if self._index is not None and current.model(model.id) == entry and not stale:
                    return False
                updated = self._build_index({m.id: m for m in current.models} | {model.id: entry})
                await asyncio.to_thread(self.forecasts.write_index, updated)
                self._index = updated
            logger.info("updated the index")
            return True
        except Exception:
            logger.exception("could not update the index")
            return False

