"""Where networks' observations come from. Each source lists its stations and reads their values as the upstream
gives them (its field names and units, UTC times); `upslope.stations.normalize` turns them into observed variables.
"""

import os
from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

import httpx
from attrs import define, field

from upslope.config import AwdbSourceConfig, Network, SnowobsSourceConfig, StationSourceConfig

# Every upstream request has a timeout. AWDB answers a batch of a hundred stations in about 10 s.
DEFAULT_TIMEOUT = httpx.Timeout(60.0, connect=10.0)
USER_AGENT = "upslope-weather/1.0"


@define(frozen=True)
class UpstreamStation:
    """A station as an upstream lists it.

    Attributes:
        upstream_id: The upstream's id, e.g. `28` or `679:WA:SNTL`.
        name: Display name.
        lat: Latitude, degrees.
        lon: Longitude, degrees.
        elevation_m: Elevation, metres; None when unknown.
        timezone: IANA time zone.
        region: State or province.
        country: ISO country code.
        operator: Who runs it.
        active: Whether the upstream lists it as active.
        extra: Upstream-specific details a source needs (e.g. AWDB's UTC offset), not stored.
    """

    upstream_id: str
    name: str
    lat: float
    lon: float
    elevation_m: float | None
    timezone: str | None = None
    region: str | None = None
    country: str | None = None
    operator: str | None = None
    active: bool = True
    extra: dict[str, object] = field(factory=dict, eq=False)


@define(frozen=True)
class UpstreamValue:
    """One value as an upstream gives it.

    Attributes:
        upstream_id: The station's upstream id.
        field: The upstream's name for the variable.
        time: Unix seconds (UTC).
        value: The value, in `units`.
        units: Its units, as the upstream spells them.
    """

    upstream_id: str
    field: str
    time: int
    value: float
    units: str


@define(frozen=True)
class ListedStation:
    """A station of another upstream that a network's upstream lists among its own: NWAC's snowobs feed lists the
    SNOTEL stations NWAC uses.

    Attributes:
        source: The upstream it belongs to, as a network's config names it, e.g. `AwdbSourceConfig(network="SNTL")`.
        upstream_id: Its id there, e.g. `1011:WA:SNTL`.
    """

    source: StationSourceConfig
    upstream_id: str


@define(frozen=True)
class StationListing:
    """The stations a network's upstream lists.

    Attributes:
        stations: The network's own.
        elsewhere: Other upstreams' stations it lists too.
    """

    stations: list[UpstreamStation]
    elsewhere: list[ListedStation] = field(factory=list)


class StationSource(Protocol):
    """A network's upstream."""

    async def stations(self) -> StationListing:
        """The network's stations, and those of other upstreams it lists."""
        ...

    async def observations(
        self, stations: Sequence[UpstreamStation], fields: Sequence[str], start: datetime, end: datetime
    ) -> list[UpstreamValue]:
        """Values of `fields` from `stations`, observed from `start` to `end` (UTC, both included)."""
        ...


class UnavailableSource:
    """A network's source that can't be used (e.g. its token isn't set): every check of it fails, saying why, while
    the other networks carry on."""

    def __init__(self, reason: str) -> None:
        self.reason = reason

    async def stations(self) -> StationListing:
        raise RuntimeError(self.reason)

    async def observations(
        self, stations: Sequence[UpstreamStation], fields: Sequence[str], start: datetime, end: datetime
    ) -> list[UpstreamValue]:
        raise RuntimeError(self.reason)


def build_source(network: Network, client: httpx.AsyncClient) -> StationSource:
    """The source a network's config names; an `UnavailableSource` for a snowobs network without `SNOWOBS_TOKEN`."""
    from upslope.stations.sources.awdb import AwdbSource
    from upslope.stations.sources.snowobs import SnowobsSource

    match network.source:
        case SnowobsSourceConfig(source=source):
            token = os.environ.get("SNOWOBS_TOKEN", "")
            if not token:
                return UnavailableSource("SNOWOBS_TOKEN isn't set")
            return SnowobsSource(client, token, source)
        case AwdbSourceConfig(network=code):
            return AwdbSource(client, code)
    raise AssertionError(network.source)


def new_client() -> httpx.AsyncClient:
    """An HTTP client for upstreams, with the default timeout."""
    return httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True)
