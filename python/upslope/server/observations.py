"""Weather station observations API (`/obs`): the station catalog, each station's latest values and summary, and
its hourly series, as JSON (or GeoJSON, CSV). See the "Observations API" section of `python/README.md`.

Answered from memory: `ObservationsCache` keeps the catalog and the last `HOT_DAYS` days of every network's day
files, written by the stations loop (another process), and refreshes them in the background with ETags. Older days
are read from storage when asked for, and a few are kept.
"""

import asyncio
import csv
import io
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from cattrs.preconf.json import make_converter
from litestar import Controller, Response, get
from litestar.datastructures import State
from litestar.exceptions import NotFoundException, ServiceUnavailableException, ValidationException
from litestar.params import FromPath, Parameter

from upslope.clients.observations import ObservationStore
from upslope.config import StationsConfig
from upslope.logging import get_logger
from upslope.stations.query import (
    DayIndex,
    Part,
    SensorSummary,
    Series,
    build_series,
    days_between,
    hourly_axis,
    matches,
    parts,
    summarize,
    views,
)
from upslope.stations.spec import Station, StationCatalog, StationsStatus

logger = get_logger(__name__)
converter = make_converter()
# summaries leave out what doesn't apply (a temperature has no total), which is most of /obs/latest's size
summary_converter = make_converter(omit_if_default=True)

# Days of every network kept in memory (about 30 MB for NWAC and SNOTEL)
HOT_DAYS = 14
# Older day files kept after a request reads them
COLD_DAYS = 64
# An older day file in memory is checked again (a conditional read) when a request needs it this long after it was
# last read, so a backfill or a revision shows within one stations check
COLD_REVALIDATE = timedelta(minutes=15)
# Most hours one timeseries request may span
MAX_HOURS = 31 * 24
DEFAULT_HOURS = 72
# Times a request may ask for: anything outside is a mistake, and far outside can't be represented
EARLIEST_TIME = int(datetime(1900, 1, 1, tzinfo=UTC).timestamp())
LATEST_TIME = int(datetime(2200, 1, 1, tzinfo=UTC).timestamp())
# Every refresh re-reads today and yesterday (the stations loop rewrites them every check); older days in memory
# are re-read every this many refreshes, to pick up a backfill
FULL_REFRESH_EVERY = 10

# Recent data changes every check (15 minutes); responses about the past barely change
RECENT_CACHE_CONTROL = "public, max-age=60"
PAST_CACHE_CONTROL = "public, max-age=3600"


class ObservationsCache:
    """The station catalog and recent observations in memory, refreshed in the background.

    Args:
        store: Where the stations loop writes observations.
        config: The stations config.
        refresh_interval: Seconds between refreshes.
        now: Clock, for tests.
        sleep: Sleep function, for tests.
    """

    def __init__(
        self,
        store: ObservationStore,
        config: StationsConfig,
        refresh_interval: float = 60.0,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.store = store
        self.config = config
        self.now = now
        self._refresh_interval = refresh_interval
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._loaded = False
        self._refreshes = 0
        self._catalog: StationCatalog | None = None
        self._catalog_etag: str | None = None
        self._stations: dict[str, Station] = {}
        self._status: StationsStatus | None = None
        self._hot: dict[tuple[str, date], tuple[DayIndex | None, str | None]] = {}
        # (network, day) -> the day file (None if there isn't one), its ETag, and when it was last read
        self._cold: OrderedDict[tuple[str, date], tuple[DayIndex | None, str | None, datetime]] = OrderedDict()
        self._summaries: dict[int, tuple[int, dict[str, dict[str, SensorSummary]]]] = {}

    # --- refreshing

    def _refresh_sync(self, full: bool) -> None:
        catalog, etag = self.store.read_catalog(if_none_match=self._catalog_etag)
        if catalog is not None or etag is None:
            self._catalog, self._catalog_etag = catalog, etag
            stations = catalog.stations if catalog else []
            self._stations = {s.id: s for s in [*stations, *views(self.config, stations)]}
        self._status = self.store.read_status()
        today = self.now().astimezone(UTC).date()
        window = [today - timedelta(days=i) for i in range(HOT_DAYS)]
        hot = {}
        for network in self.config.networks:
            for day in window:
                key = (network.id, day)
                index, etag = self._hot.get(key, (None, None))
                if key in self._hot and day < today - timedelta(days=1) and not full:
                    hot[key] = (index, etag)
                    continue
                table, new_etag = self.store.read_day(network.id, day, if_none_match=etag)
                if table is not None:
                    index = DayIndex(table)
                elif new_etag is None:
                    index = None
                hot[key] = (index, new_etag)
        self._hot = hot

    async def refresh(self) -> None:
        """Read the catalog, status and recent days from storage now. Raises if storage can't be read."""
        async with self._lock:
            full = self._refreshes % FULL_REFRESH_EVERY == 0
            await asyncio.to_thread(self._refresh_sync, full)
            self._refreshes += 1
            self._loaded = True

    async def run_forever(self) -> None:
        """Refresh every `refresh_interval` seconds until cancelled; a failed refresh is logged and retried."""
        while True:
            await self._sleep(self._refresh_interval)
            try:
                await self.refresh()
            except Exception:
                logger.exception("could not refresh observations; serving the last ones read")

    async def ready(self) -> None:
        """Read storage first if nothing has been read yet."""
        if not self._loaded:
            async with self._lock:
                if not self._loaded:
                    await asyncio.to_thread(self._refresh_sync, True)
                    self._refreshes += 1
                    self._loaded = True

    # --- reading

    @property
    def stations(self) -> list[Station]:
        return list(self._stations.values())

    @property
    def status(self) -> StationsStatus | None:
        return self._status

    def station(self, station_id: str) -> Station | None:
        return self._stations.get(station_id)

    def attribution(self) -> dict[str, str]:
        return {network.id: network.attribution for network in self.config.networks}

    def _day(self, network: str, day: date) -> DayIndex | None:
        hot = self._hot.get((network, day))
        if hot is not None:
            return hot[0]
        cold = self._cold.get((network, day))
        return cold[0] if cold is not None else None

    def _read_cold(self, network: str, day: date) -> None:
        key = (network, day)
        index, etag, _ = self._cold.get(key, (None, None, None))
        table, new_etag = self.store.read_day(network, day, if_none_match=etag)
        if table is not None:
            index = DayIndex(table)
        elif new_etag is None:
            index = None  # there's no such file (any more)
        self._cold[key] = (index, new_etag, self.now())
        self._cold.move_to_end(key)
        while len(self._cold) > COLD_DAYS:
            self._cold.popitem(last=False)

    async def series(self, station: Station, sensors: list[Part], start: int, end: int) -> Series:
        """A station's hourly values from `start` to `end` (Unix seconds)."""
        times = hourly_axis(start, end)
        if len(times):
            wanted = {(p.network, day) for p in sensors for day in days_between(int(times[0]), int(times[-1]))}
            stale_before = self.now() - COLD_REVALIDATE
            for network, day in sorted(wanted - set(self._hot)):
                cold = self._cold.get((network, day))
                if cold is not None and cold[2] > stale_before:
                    self._cold.move_to_end((network, day))
                else:
                    await asyncio.to_thread(self._read_cold, network, day)
        return build_series(station, sensors, times, self._day, self.attribution())

    def summaries(self, hours: int) -> dict[str, dict[str, SensorSummary]]:
        """Every station's summary over the last `hours` hours, worked out once per refresh."""
        cached = self._summaries.get(hours)
        if cached is not None and cached[0] == self._refreshes:
            return cached[1]
        end = int(self.now().timestamp())
        times = hourly_axis(end - hours * 3600, end)
        kinds = {variable.id: variable.kind for variable in self.config.variables}
        out = {}
        for station in self._stations.values():
            sensors = parts(station)
            series = build_series(station, sensors, times, self._day, {})
            out[station.id] = summarize(series, kinds, {p.sensor.id: p.sensor.variable for p in sensors})
        self._summaries[hours] = (self._refreshes, out)
        return out


def parse_time(value: str | None, name: str) -> int | None:
    """A request's time: Unix seconds, or ISO 8601 (UTC when it has no offset)."""
    if value is None or value == "":
        return None
    if re.fullmatch(r"-?\d+", value):
        seconds = int(value)
    else:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            seconds = int(parsed.timestamp())
        except (ValueError, OverflowError):
            raise ValidationException(f"{name} must be Unix seconds or ISO 8601, not {value!r}") from None
    if not EARLIEST_TIME <= seconds <= LATEST_TIME:
        raise ValidationException(f"{name} must be between 1900 and 2200, not {value!r}")
    return seconds


def _ids(value: str | None) -> list[str] | None:
    return None if not value else [part.strip() for part in value.split(",") if part.strip()]


def _bbox(value: str | None) -> tuple[float, float, float, float] | None:
    if not value:
        return None
    try:
        west, south, east, north = (float(part) for part in value.split(","))
    except ValueError:
        raise ValidationException("bbox must be west,south,east,north in degrees") from None
    return west, south, east, north


def _feature(station: Station) -> dict:
    properties = converter.unstructure(station)
    lon, lat = properties.pop("lon"), properties.pop("lat")
    return {"type": "Feature", "id": station.id, "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": properties}


def _csv(series: Series) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    sensors = list(series.series)
    writer.writerow(["time", *(f"{sensor} ({series.units[sensor]})" for sensor in sensors)])
    for i, time in enumerate(series.times):
        row = [datetime.fromtimestamp(time, UTC).strftime("%Y-%m-%dT%H:%MZ")]
        row += ["" if (v := series.series[s][i]) is None else f"{v:g}" for s in sensors]
        writer.writerow(row)
    return out.getvalue()


class ObservationsController(Controller):
    """Serves weather station observations. Expects `state.observations` (ObservationsCache, or None)."""

    path = "/obs"

    @staticmethod
    async def _cache(state: State) -> ObservationsCache:
        cache: ObservationsCache | None = state.observations
        if cache is None:
            raise ServiceUnavailableException("observations aren't enabled on this server (no stations in the config)")
        await cache.ready()
        return cache

    @staticmethod
    def _station(cache: ObservationsCache, station_id: str) -> Station:
        station = cache.station(station_id)
        if station is None:
            raise NotFoundException(f"no station {station_id!r}")
        return station

    @get("/variables")
    async def variables(self, state: State) -> Response:
        cache = await self._cache(state)
        body = {
            "variables": [converter.unstructure(variable) for variable in cache.config.variables],
            "networks": [
                {"id": n.id, "name": n.name, "attribution": n.attribution, "url": n.url} for n in cache.config.networks
            ],
        }
        return Response(body, headers={"Cache-Control": PAST_CACHE_CONTROL})

    @get("/status")
    async def status(self, state: State) -> Response:
        cache = await self._cache(state)
        status = cache.status
        return Response(None if status is None else converter.unstructure(status), headers={"Cache-Control": RECENT_CACHE_CONTROL})

    @get("/stations")
    async def stations(
        self,
        state: State,
        network: Annotated[str | None, Parameter(description="Comma-separated network ids.")] = None,
        kind: Annotated[Literal["station", "view"] | None, Parameter(description="Only stations or only views.")] = None,
        bbox: Annotated[str | None, Parameter(description="west,south,east,north in degrees.")] = None,
        q: Annotated[str | None, Parameter(description="Words that must all be in the id, name or region.")] = None,
        active: Annotated[bool | None, Parameter(description="Only active (or inactive) stations.")] = None,
        format: Annotated[Literal["json", "geojson"], Parameter(description="JSON, or a GeoJSON FeatureCollection.")] = "json",
    ) -> Response:
        cache = await self._cache(state)
        networks, box = _ids(network), _bbox(bbox)
        words = (q or "").lower().split()
        chosen = [
            station
            for station in cache.stations
            if (networks is None or station.network in networks)
            and (kind is None or station.kind == kind)
            and (active is None or station.active == active)
            and (box is None or (box[0] <= station.lon <= box[2] and box[1] <= station.lat <= box[3]))
            and matches(station, words)
        ]
        headers = {"Cache-Control": RECENT_CACHE_CONTROL}
        if format == "geojson":
            body = {"type": "FeatureCollection", "features": [_feature(station) for station in chosen]}
            return Response(body, headers=headers, media_type="application/geo+json")
        return Response({"stations": converter.unstructure(chosen)}, headers=headers)

    @get("/stations/{station_id:str}")
    async def station(self, state: State, station_id: FromPath[str]) -> Response:
        cache = await self._cache(state)
        return Response(converter.unstructure(self._station(cache, station_id)), headers={"Cache-Control": RECENT_CACHE_CONTROL})

    @get("/latest")
    async def latest(
        self,
        state: State,
        ids: Annotated[str | None, Parameter(description="Comma-separated station (or view) ids; default all.")] = None,
        network: Annotated[str | None, Parameter(description="Comma-separated network ids.")] = None,
        hours: Annotated[int, Parameter(ge=1, le=168, description="The summary's window, ending now.")] = 24,
    ) -> Response:
        cache = await self._cache(state)
        wanted, networks = _ids(ids), _ids(network)
        if wanted is not None and (unknown := [i for i in wanted if cache.station(i) is None]):
            raise NotFoundException(f"no stations {', '.join(unknown)}")
        summaries = await asyncio.to_thread(cache.summaries, hours)
        stations = []
        for station in cache.stations:
            if wanted is not None and station.id not in wanted:
                continue
            if networks is not None and station.network not in networks:
                continue
            summary = summaries.get(station.id, {})
            stations.append({"id": station.id, "last_obs": station.last_obs, "summary": summary_converter.unstructure(summary)})
        body = {"generated_at": int(cache.now().timestamp()), "hours": hours, "stations": stations}
        return Response(body, headers={"Cache-Control": RECENT_CACHE_CONTROL})

    @get("/stations/{station_id:str}/timeseries")
    async def timeseries(
        self,
        state: State,
        station_id: FromPath[str],
        start: Annotated[str | None, Parameter(description="Unix seconds or ISO 8601; default 72 hours before end.")] = None,
        end: Annotated[str | None, Parameter(description="Unix seconds or ISO 8601; default now.")] = None,
        variables: Annotated[str | None, Parameter(description="Comma-separated variable or sensor ids; default all.")] = None,
        format: Annotated[Literal["json", "csv"], Parameter(description="JSON, or CSV with a column per sensor.")] = "json",
    ) -> Response:
        cache = await self._cache(state)
        station = self._station(cache, station_id)
        now = int(cache.now().timestamp())
        end_s = parse_time(end, "end") or now
        start_s = parse_time(start, "start") or end_s // 3600 * 3600 - DEFAULT_HOURS * 3600
        if end_s < start_s:
            raise ValidationException("end is before start")
        if (end_s - start_s) / 3600 > MAX_HOURS:
            raise ValidationException(f"a request may span at most {MAX_HOURS} hours")
        sensors = parts(station)
        if (chosen := _ids(variables)) is not None:
            sensors = [p for p in sensors if p.sensor.id in chosen or p.sensor.variable in chosen]
        series = await cache.series(station, sensors, start_s, end_s)
        recent = end_s > now - 2 * 86400
        headers = {"Cache-Control": RECENT_CACHE_CONTROL if recent else PAST_CACHE_CONTROL}
        if format == "csv":
            headers["Content-Disposition"] = f'attachment; filename="{station.id}.csv"'
            if series.attribution:
                headers["X-Data-Attribution"] = "; ".join(series.attribution)
            return Response(_csv(series), headers=headers, media_type="text/csv")
        return Response(converter.unstructure(series), headers=headers)
