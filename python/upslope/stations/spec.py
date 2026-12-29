"""The station catalog and status as stored (`observations/catalog.json`, `observations/status.json`) and served.

A station has sensors: one observed variable each, keyed by the variable's id (`air_temperature`), or
`<variable>@<label>` when one station (a view) has several of the same. Fields are only ever added, never
repurposed, so readers can ignore keys they don't know.
"""

from datetime import datetime
from typing import Literal, Self

from attrs import define, field
from cattrs.preconf.json import make_converter

converter = make_converter()


@define
class Sensor:
    """One observed variable at a station.

    Attributes:
        id: Its key in the station's series: the variable id, or `<variable>@<label>` in a view.
        variable: The observed variable.
        units: Units of its values (the variable's).
        upstream: The upstream field it comes from, e.g. `air_temp` or `TOBS`.
        derived: Whether its values were computed rather than read (e.g. hourly amounts from a gauge's total).
        station: In a view: the station it comes from.
        label: In a view: the label its station has there, e.g. `Summit`.
        elevation_m: In a view: its station's elevation, when it isn't the view's.
    """

    id: str
    variable: str
    units: str
    upstream: str
    derived: bool = False
    station: str | None = None
    label: str | None = None
    elevation_m: float | None = None


@define
class Station:
    """A weather station, or a view (a composite of several stations' sensors).

    Attributes:
        id: `<network>-<upstream id>` (`nwac-28`, `snotel-679-wa`), or a view's id.
        name: Display name.
        lat: Latitude, degrees.
        lon: Longitude, degrees.
        elevation_m: Elevation, metres; None when unknown.
        sensors: Its sensors, in the observed variables' order.
        kind: `station`, or `view`.
        network: The network it belongs to; None for a view.
        upstream_id: The upstream's id for it, e.g. `28` (snowobs) or `679:WA:SNTL` (AWDB).
        timezone: IANA time zone, for display.
        region: State or province, e.g. `WA`.
        country: ISO country code.
        operator: Who runs it, if the upstream says.
        active: Whether the upstream lists it as active.
        last_obs: Unix seconds of its newest stored observation; None before it has one.
        stations: For a view: the stations its sensors come from.
        listed_by: Other networks whose upstream lists it too, e.g. `["nwac"]` for a SNOTEL station NWAC uses.
    """

    id: str
    name: str
    lat: float
    lon: float
    elevation_m: float | None
    sensors: list[Sensor] = field(factory=list)
    kind: Literal["station", "view"] = "station"
    network: str | None = None
    upstream_id: str | None = None
    timezone: str | None = None
    region: str | None = None
    country: str | None = None
    operator: str | None = None
    active: bool = True
    last_obs: int | None = None
    stations: list[str] = field(factory=list)
    listed_by: list[str] = field(factory=list)


@define
class StationCatalog:
    """Every network's stations (`observations/catalog.json`), rewritten by the stations loop as they change.

    Attributes:
        stations: Stations, by network in config order, then by id.
        updated_at: When it was written.
    """

    stations: list[Station]
    updated_at: datetime

    def to_json(self) -> bytes:
        return converter.dumps(self).encode()

    @classmethod
    def from_json(cls, data: bytes) -> Self:
        return converter.loads(data, cls)


@define
class NetworkStatus:
    """How one network's last check went.

    Attributes:
        id: Network id.
        state: `ok` or `failed`.
        checked_at: When the check finished.
        seconds: How long it took.
        stations: Stations the upstream listed.
        values: Values stored.
        newest_obs: Unix seconds of the newest observation stored.
        last_success_at: When a check last succeeded.
        consecutive_failures: Failed checks in a row.
        error: What went wrong, when it failed.
    """

    id: str
    state: Literal["ok", "failed"]
    checked_at: datetime
    seconds: float
    stations: int = 0
    values: int = 0
    newest_obs: int | None = None
    last_success_at: datetime | None = None
    consecutive_failures: int = 0
    error: str | None = None


@define
class StationsStatus:
    """The stations loop's health (`observations/status.json`).

    Attributes:
        check: The loop's check number since it started.
        finished_at: When the last check finished.
        next_check_at: When the next one is due.
        networks: Each network's last check.
    """

    check: int
    finished_at: datetime
    next_check_at: datetime | None
    networks: list[NetworkStatus]

    def to_json(self) -> bytes:
        return converter.dumps(self).encode()

    @classmethod
    def from_json(cls, data: bytes) -> Self:
        return converter.loads(data, cls)

    def network(self, network_id: str) -> NetworkStatus | None:
        return next((n for n in self.networks if n.id == network_id), None)
