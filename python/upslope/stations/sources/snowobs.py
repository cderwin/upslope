"""The snowobs weather API (api.snowobs.com/wx/v1; OpenAPI at /wx/v1/openapi.json), which serves NWAC's stations.

A token (`SNOWOBS_TOKEN`, a query parameter) scopes which stations it tracks. `station/data/current/` lists them
with their metadata and newest values; `station/data/timeseries/` gives a time range for a comma-separated list of
station ids. Values come in US units (named in each response's `UNITS`) at UTC times; missing values are left out.
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import httpx

from upslope.config import AwdbSourceConfig
from upslope.logging import get_logger
from upslope.stations.sources import ListedStation, StationListing, UpstreamStation, UpstreamValue

logger = get_logger(__name__)

BASE_URL = "https://api.snowobs.com/wx/v1"
# Stations per timeseries request: keeps each answer to a few hundred KB
BATCH = 60
FEET = 0.3048
# Dataloggers' codes for a missing value, which snowobs passes through
MISSING = frozenset({-7999.0, -9999.0})
# `US/Pacific` is a legacy alias
TIMEZONES = {"US/Pacific": "America/Los_Angeles"}


class SnowobsError(RuntimeError):
    """A snowobs request failed. The message never includes the URL, which carries the token."""


class SnowobsSource:
    """One snowobs source (`nwac`) of the stations the token tracks.

    Args:
        client: HTTP client (with a timeout).
        token: The API token.
        source: snowobs' name for the network.
        base_url: The API's root.
    """

    def __init__(self, client: httpx.AsyncClient, token: str, source: str, base_url: str = BASE_URL) -> None:
        self._client = client
        self._token = token
        self._source = source
        self._base_url = base_url

    async def _get(self, path: str, params: dict[str, str]) -> dict:
        try:
            response = await self._client.get(f"{self._base_url}/{path}", params={**params, "token": self._token})
        except httpx.HTTPError as e:
            raise SnowobsError(f"snowobs {path}: {type(e).__name__}") from None
        if response.status_code == 204:  # no stations match
            return {}
        if response.status_code != 200:
            raise SnowobsError(f"snowobs {path}: HTTP {response.status_code}")
        return response.json()

    async def stations(self) -> StationListing:
        data = await self._get("station/data/current/", {"units": "default"})
        entries = data.get("STATION") or ()
        return StationListing(
            stations=[_station(entry) for entry in entries if entry.get("source") == self._source],
            elsewhere=[listed for entry in entries if (listed := _listed(entry)) is not None],
        )

    async def observations(
        self, stations: Sequence[UpstreamStation], fields: Sequence[str], start: datetime, end: datetime
    ) -> list[UpstreamValue]:
        values: list[UpstreamValue] = []
        ids = [station.upstream_id for station in stations]
        for i in range(0, len(ids), BATCH):
            data = await self._get(
                "station/data/timeseries/",
                {
                    "stid": ",".join(ids[i : i + BATCH]),
                    "source": self._source,
                    "start_date": _timestamp(start),
                    "end_date": _timestamp(end),
                    "output": "records",
                    "units": "default",
                },
            )
            values.extend(parse_timeseries(data, fields, self._source))
        return values


def parse_timeseries(data: dict, fields: Sequence[str], source: str) -> list[UpstreamValue]:
    """The values of `fields` in a `station/data/timeseries/` response (`output=records`)."""
    units = data.get("UNITS") or {}
    values = []
    for entry in data.get("STATION") or ():
        if entry.get("source") != source:
            continue
        stid = str(entry["stid"])
        for record in entry.get("observations") or ():
            time = int(datetime.fromisoformat(record["date_time"].replace("Z", "+00:00")).timestamp())
            for name in fields:
                value = record.get(name)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value not in MISSING and name in units:
                    values.append(UpstreamValue(stid, name, time, float(value), units[name]))
    return values


def _station(entry: dict) -> UpstreamStation:
    meta = entry.get("meta") or {}
    elevation = entry.get("elevation")
    timezone = entry.get("timezone")
    return UpstreamStation(
        upstream_id=str(entry["stid"]),
        name=entry["name"].strip(),
        lat=float(entry["latitude"]),
        lon=float(entry["longitude"]),
        elevation_m=None if elevation is None else round(float(elevation) * FEET, 1),
        timezone=TIMEZONES.get(timezone, timezone),
        region=meta.get("state"),
        country="US",
        operator=meta.get("weather_station_partner"),
        active=meta.get("status", "ACTIVE") != "INACTIVE",
    )


def _listed(entry: dict) -> ListedStation | None:
    """Another source's station the token tracks too, when we know its upstream: snowobs' `snotel` entries are NRCS
    AWDB stations, named by their triplet's parts in `meta`."""
    if entry.get("source") != "snotel":
        return None
    meta = entry.get("meta") or {}
    number, state, code = meta.get("stationid"), meta.get("statecode"), meta.get("networkcode")
    if not (number and state and code):
        return None
    return ListedStation(AwdbSourceConfig(network=str(code)), f"{number}:{state}:{code}")


def _timestamp(time: datetime) -> str:
    return time.astimezone(UTC).strftime("%Y%m%d%H%M")
