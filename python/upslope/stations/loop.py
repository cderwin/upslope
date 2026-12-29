"""The stations loop (`upslope stations-loop`): reads every network's new observations on the clock.

Each check lists a network's stations, reads the last `lookback_hours` of their values (so late and revised values
are picked up), normalizes them and merges them into the day files, then updates the catalog and status. Networks
are checked concurrently; one failing never stops the others or the loop. It's the only writer of `observations/`.
"""

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta

import pyarrow as pa
from attrs import define, evolve, field

from upslope.clients.observations import ObservationStore, split_days
from upslope.config import Network, StationsConfig
from upslope.logging import get_logger, log_context
from upslope.schedule import run_on_schedule, seconds_until_next
from upslope.stations.normalize import normalize, station_id
from upslope.stations.sources import ListedStation, StationSource, UpstreamStation
from upslope.stations.spec import NetworkStatus, Sensor, Station, StationCatalog, StationsStatus

logger = get_logger(__name__)

DEFAULT_INTERVAL = timedelta(minutes=15)
# Most time one network's check may take; every request has its own timeout, this catches anything that still hangs
NETWORK_TIMEOUT = timedelta(minutes=10)


@define
class NetworkResult:
    """What a network's check found: its stations (and other networks' its upstream lists), and the values stored (all
    of the touched days)."""

    stations: list[UpstreamStation]
    stored: pa.Table
    values: int
    elsewhere: list[ListedStation] = field(factory=list)


@define
class StationsLoop:
    """Checks every network on the clock.

    Attributes:
        config: The stations config.
        store: Where observations go.
        sources: Network id -> its source.
        interval: Time between checks; should divide a day evenly.
        network_timeout: Most time a network's check may take.
        now: Clock, for tests.
        sleep: Sleep function, for tests.
    """

    config: StationsConfig
    store: ObservationStore
    sources: Mapping[str, StationSource]
    interval: timedelta = DEFAULT_INTERVAL
    network_timeout: timedelta = NETWORK_TIMEOUT
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    checks: int = field(default=0, init=False)
    status: StationsStatus | None = field(default=None, init=False)
    catalog: StationCatalog | None = field(default=None, init=False)

    async def run_forever(self, run_immediately: bool = False) -> None:
        """Run a check at every slot, forever. Only cancellation stops it."""
        self.status = await self._read(self.store.read_status, "status")
        self.catalog = await self._read(lambda: self.store.read_catalog()[0], "catalog")
        logger.info("stations loop started: %d networks, checking every %s", len(self.config.networks), self.interval)

        async def check() -> None:
            await self.run_check()

        await run_on_schedule(check, self.interval, self.now, self.sleep, run_immediately)

    async def run_check(self, networks: list[str] | None = None, lookback: timedelta | None = None) -> StationsStatus:
        """Check networks once and record the outcome. Never raises, except when cancelled.

        Args:
            networks: Ids of the networks to check; None for all.
            lookback: How far back to read, instead of each network's `lookback_hours` (a backfill).

        Returns:
            The status written.
        """
        self.checks += 1
        with log_context(f"stations check {self.checks}"):
            # a one-shot check (`upslope stations`) starts with neither: it carries on the stored history, keeping the
            # networks it doesn't check and their failure counts
            if self.status is None:
                self.status = await self._read(self.store.read_status, "status")
            if self.catalog is None:
                self.catalog = await self._read(lambda: self.store.read_catalog()[0], "catalog")
            chosen = [n for n in self.config.networks if networks is None or n.id in networks]
            end = self.now()
            results = await asyncio.gather(*(self._check(network, end, lookback) for network in chosen))
            previous = {s.id: s for s in self.status.networks} if self.status else {}
            catalog = self.catalog.stations if self.catalog else []
            statuses = dict(previous)
            listings: list[tuple[Network, NetworkResult]] = []
            for network, (status, result) in zip(chosen, results, strict=True):
                last = previous.get(network.id)
                if status.state == "ok":
                    status = evolve(status, last_success_at=status.checked_at)
                    if result is not None:
                        catalog = update_catalog(catalog, network, self.config, result)
                        listings.append((network, result))
                else:
                    status = evolve(
                        status,
                        last_success_at=last.last_success_at if last else None,
                        consecutive_failures=(last.consecutive_failures if last else 0) + 1,
                    )
                statuses[network.id] = status
            # once every network's stations are in, so a station new to the catalog is marked in the same check
            for network, result in listings:
                catalog = mark_listed(catalog, network, self.config, result)
            finished = self.now()
            self.catalog = written_catalog = StationCatalog(stations=catalog, updated_at=finished)
            order = [n.id for n in self.config.networks]
            self.status = written_status = StationsStatus(
                check=self.checks,
                finished_at=finished,
                next_check_at=finished + timedelta(seconds=seconds_until_next(finished, self.interval)),
                networks=sorted(statuses.values(), key=lambda s: order.index(s.id) if s.id in order else len(order)),
            )
            await self._write(lambda: self.store.write_catalog(written_catalog), "catalog")
            await self._write(lambda: self.store.write_status(written_status), "status")
            return written_status

    async def _check(
        self, network: Network, end: datetime, lookback: timedelta | None
    ) -> tuple[NetworkStatus, NetworkResult | None]:
        started = time.monotonic()
        with log_context(network.id):
            try:
                async with asyncio.timeout(self.network_timeout.total_seconds()):
                    result = await self._read_network(network, end, lookback)
            except Exception as e:
                logger.exception("check failed")
                message = str(e) or type(e).__name__
                if isinstance(e, TimeoutError):
                    message = f"stopped after {self.network_timeout}"
                status = NetworkStatus(network.id, "failed", self.now(), time.monotonic() - started, error=message)
                return status, None
            seconds = time.monotonic() - started
            newest = int(result.stored["time"].to_numpy().max()) if result.stored.num_rows else None
            logger.info("%d stations, %d values stored in %.1fs", len(result.stations), result.values, seconds)
            status = NetworkStatus(
                network.id, "ok", self.now(), seconds, stations=len(result.stations), values=result.values, newest_obs=newest
            )
            return status, result

    async def _read_network(self, network: Network, end: datetime, lookback: timedelta | None) -> NetworkResult:
        source = self.sources[network.id]
        listing = await source.stations()
        stations = listing.stations
        start = end - (lookback or timedelta(hours=network.lookback_hours))
        fields = sorted({f.field for f in network.variables.values()})
        values = await source.observations(stations, fields, start, end)
        table = await asyncio.to_thread(normalize, network, self.config, values)
        stored = []
        for day, rows in sorted(split_days(table).items()):
            stored.append(await asyncio.to_thread(self.store.merge_day, network.id, day, rows))
        merged = pa.concat_tables(stored) if stored else table
        return NetworkResult(stations=stations, stored=merged, values=table.num_rows, elsewhere=listing.elsewhere)

    async def _read[T](self, read: Callable[[], T], what: str) -> T | None:
        try:
            return await asyncio.to_thread(read)
        except Exception:
            logger.exception("could not read the stations %s; starting afresh", what)
            return None

    async def _write(self, write: Callable[[], None], what: str) -> None:
        try:
            await asyncio.to_thread(write)
        except Exception:
            logger.exception("could not write the stations %s", what)


def update_catalog(
    catalog: list[Station], network: Network, config: StationsConfig, result: NetworkResult
) -> list[Station]:
    """The catalog with a network's stations as its upstream now lists them.

    Sensors are those seen in the stored days plus those the catalog had, so a station keeps a sensor that's quiet
    for a while. A station the upstream no longer lists stays, inactive, so its history can still be read. Stations
    keep their `listed_by` (see `mark_listed`).
    """
    previous = {station.id: station for station in catalog if station.network == network.id}
    seen: dict[str, set[str]] = {}
    newest: dict[str, int] = {}
    if result.stored.num_rows:
        grouped = result.stored.group_by(["station", "sensor"]).aggregate([("time", "max")])
        for sid, sensor, last in zip(
            grouped["station"].to_pylist(), grouped["sensor"].to_pylist(), grouped["time_max"].to_pylist(), strict=True
        ):
            seen.setdefault(sid, set()).add(sensor)
            newest[sid] = max(newest.get(sid, last), last)

    def sensors(sid: str, before: Station | None) -> list[Sensor]:
        have = seen.get(sid, set()) | {s.id for s in before.sensors} if before else seen.get(sid, set())
        return [
            Sensor(
                id=variable_id,
                variable=variable_id,
                units=config.variable(variable_id).units,
                upstream=source.field,
                derived=source.derive != "value",
            )
            for variable_id, source in network.variables.items()
            if variable_id in have
        ]

    stations = {}
    for upstream in result.stations:
        sid = station_id(network.id, upstream.upstream_id)
        before = previous.get(sid)
        last_obs = max(filter(None, (newest.get(sid), before.last_obs if before else None)), default=None)
        stations[sid] = Station(
            id=sid,
            name=upstream.name,
            lat=upstream.lat,
            lon=upstream.lon,
            elevation_m=upstream.elevation_m,
            sensors=sensors(sid, before),
            network=network.id,
            upstream_id=upstream.upstream_id,
            timezone=upstream.timezone,
            region=upstream.region,
            country=upstream.country,
            operator=upstream.operator,
            active=upstream.active,
            last_obs=last_obs,
            listed_by=before.listed_by if before else [],
        )
    for sid, before in previous.items():
        if sid not in stations:
            stations[sid] = evolve(before, active=False)
    others = [station for station in catalog if station.network != network.id]
    order = {n.id: i for i, n in enumerate(config.networks)}
    merged = others + sorted(stations.values(), key=lambda s: s.id)
    return sorted(merged, key=lambda s: (order.get(s.network or "", len(order)), _natural(s.id)))


def mark_listed(catalog: list[Station], network: Network, config: StationsConfig, result: NetworkResult) -> list[Station]:
    """The catalog with other networks' stations that a network's upstream lists marked `listed_by` it, and those it
    no longer lists unmarked."""
    listed = {
        station_id(other.id, ref.upstream_id)
        for ref in result.elsewhere
        for other in config.networks
        if other.source == ref.source and other.id != network.id
    }

    def mark(station: Station) -> Station:
        if station.network == network.id:
            return station
        networks = [n for n in station.listed_by if n != network.id] + ([network.id] if station.id in listed else [])
        return station if networks == station.listed_by else evolve(station, listed_by=networks)

    return [mark(station) for station in catalog]


def _natural(text: str) -> list[object]:
    """Sort key that puts `nwac-2` before `nwac-10`."""
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]
