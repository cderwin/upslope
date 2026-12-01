"""Forecast API for the webapp: `GET /fx/status`, each map model's newest and kept runs, so the webapp can find
manifests; the map's layers and which models have each, so it can list them before loading any manifest; the
sync's health; and `data_url`, where browsers read the forecast files from the public bucket.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from attrs import define
from cattrs.preconf.json import make_converter
from litestar import Controller, Response, get
from litestar.datastructures import State

from upslope.clients.forecasts import INDEX, STATUS, ForecastStore
from upslope.config import ForecastConfig
from upslope.logging import get_logger
from upslope.sync.manifest import ForecastIndex, ModelIndex, SyncStatus, run_path

logger = get_logger(__name__)

converter = make_converter()

STATUS_CACHE_CONTROL = "no-cache"


@define
class RunRef:
    """A run of a model, and where its files are.

    Attributes:
        initialized: Initialization time (UTC).
        path: Folder under the model's data prefix: `<data_url>/<model>/<path>/manifest.json`.
    """

    initialized: datetime
    path: str


@define
class ModelStatus:
    """What the webapp needs to know about one map model's runs.

    Attributes:
        id: Model id.
        name: Display name.
        layers: Ids of the model's map layers, in config order.
        latest: The newest run drawn, if any.
        runs: Every kept run with a manifest, newest first.
    """

    id: str
    name: str
    layers: list[str]
    latest: RunRef | None
    runs: list[RunRef]


@define
class VariableStatus:
    """A layer as the map lists it: its id (which every model's layer shares), name and heading.

    Attributes:
        id: Layer id.
        name: Display name.
        group: Heading it's listed under, e.g. `Snow`.
        short: Short label beside its group's button, e.g. `Depth` (the layer's name if the config gives none).
    """

    id: str
    name: str
    group: str | None = None
    short: str = ""


@define
class ForecastStatus:
    """Every map model's status, as served at `/fx/status`.

    Attributes:
        models: Status of each map model, in config order.
        variables: Every layer a map model shows (`{id, name, group}`), in display order.
        default_model: Model to show when the viewer hasn't picked one, or theirs lacks a layer.
        domain: (west, south, east, north) of the area point forecasts cover, in degrees; None without gridded models.
        data_url: Base URL of the forecast files (`forecasts/` in the public bucket): a run's manifest is at
            `<data_url>/<model>/<run path>/manifest.json`, and its frames' paths are relative to the run's folder.
        sync: The sync's last written status (`status.json`): whether its last check failed, each model's outcome
            and errors; None if it has never run.
        sync_overdue: The sync should have written its status again by now: it's stuck or down.
    """

    models: list[ModelStatus]
    variables: list[VariableStatus]
    default_model: str | None
    domain: tuple[float, float, float, float] | None
    data_url: str
    sync: SyncStatus | None = None
    sync_overdue: bool = False


class StatusCache:
    """The forecast status, kept in memory and refreshed in the background, so a request never waits on storage.

    It's built from `forecasts/index.json`, which the sync (another process) rewrites as each model's check
    finishes, and `status.json`. Both are re-read every `refresh_interval` seconds with their ETags, so an
    unchanged file costs one small request. The sync writes the index as each check starts, so it's missing only
    from a new bucket, until the first check. Only the first request, if the startup refresh failed, waits for
    storage.

    Whether the sync is overdue depends on the time, so it's worked out per request.
    """

    def __init__(
        self,
        store: ForecastStore,
        config: ForecastConfig,
        data_url: str,
        refresh_interval: float = 60.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._config = config
        self._data_url = data_url
        self._refresh_interval = refresh_interval
        self._now = now
        self._sleep = sleep
        self._index: ForecastIndex | None = None
        self._sync: SyncStatus | None = None
        self._etags: dict[str, str | None] = {}
        self._loaded = False
        self._lock = asyncio.Lock()

    def _read_changed(self, key: str) -> tuple[bool, bytes | None, str | None]:
        """Read an object unless it's unchanged since the last read.

        Returns:
            Whether it changed, its data (None if missing or unchanged) and its ETag, to record once parsed.
        """
        obj = self._store.storage.get_object(key, self._etags.get(key))
        if obj is None:
            return True, None, None
        if obj.not_modified:
            return False, None, obj.etag
        return True, b"".join(obj.body or ()), obj.etag

    async def _read_index(self) -> ForecastIndex | None:
        changed, data, etag = await asyncio.to_thread(self._read_changed, INDEX)
        if not changed:
            return self._index
        index = None if data is None else ForecastIndex.from_json(data)
        if index is None:
            logger.warning("the sync hasn't written %s yet; no runs to list", INDEX)
        # recorded once parsed, so a file that failed to parse is read again
        self._etags[INDEX] = etag
        return index

    async def _read_sync(self) -> SyncStatus | None:
        changed, data, etag = await asyncio.to_thread(self._read_changed, STATUS)
        if not changed:
            return self._sync
        sync = None if data is None else SyncStatus.from_json(data)
        self._etags[STATUS] = etag
        return sync

    async def _refresh(self) -> None:
        # callers hold self._lock
        index, sync = await asyncio.gather(self._read_index(), self._read_sync())
        self._index, self._sync, self._loaded = index, sync, True
        if sync is not None and self._now() > sync.overdue_after:
            logger.warning("the sync is overdue: its last status (check %d, %s) was due again by %s", sync.check, sync.state, sync.overdue_after)

    async def refresh(self) -> None:
        """Read the index and the sync's status from storage now. Raises if storage can't be read."""
        async with self._lock:
            await self._refresh()

    async def run_forever(self) -> None:
        """Refresh every `refresh_interval` seconds until cancelled; a failed refresh is logged and retried."""
        while True:
            await self._sleep(self._refresh_interval)
            try:
                await self.refresh()
            except Exception:
                logger.exception("could not refresh the forecast status; serving the last one read")

    async def get(self) -> ForecastStatus:
        """The status as of the last refresh. Reads storage first only if nothing has been read yet."""
        if not self._loaded:
            async with self._lock:
                # requests that queued behind another's first refresh reuse its result
                if not self._loaded:
                    await self._refresh()
        return self._status()

    def _status(self) -> ForecastStatus:
        index = self._index or ForecastIndex()
        config = self._config
        models = []
        for model in config.map_models:
            entry = index.model(model.id) or ModelIndex(model.id)
            latest = entry.latest
            models.append(
                ModelStatus(
                    model.id,
                    model.name,
                    [layer.id for layer in config.map_layers(model)],
                    None if latest is None else RunRef(latest.initialized, latest.path),
                    [RunRef(initialized, run_path(initialized)) for initialized in entry.runs],
                )
            )
        shown = {layer.id for model in config.map_models for layer in config.map_layers(model)}
        variables = [
            VariableStatus(layer.id, layer.name, layer.group, layer.short or layer.name)
            for layer in config.layers
            if layer.id in shown
        ]
        sync = self._sync
        overdue = sync is not None and self._now() > sync.overdue_after
        return ForecastStatus(models, variables, config.default_model, config.domain, self._data_url, sync, overdue)


class ForecastController(Controller):
    """Serves the forecast status. Expects `state.forecast_status` (StatusCache)."""

    path = "/fx"

    @get("/status")
    async def status(self, state: State) -> Response:
        status = await state.forecast_status.get()
        return Response(converter.unstructure(status), headers={"Cache-Control": STATUS_CACHE_CONTROL})
