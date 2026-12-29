"""The NRCS Air and Water Database REST API (wcc.sc.egov.usda.gov/awdbRestApi; OpenAPI at /v3/api-docs): SNOTEL.

No key. Stations are named by triplets (`679:WA:SNTL`); `*:*:SNTL` is every SNOTEL station. A `/data` request may
cover at most 1000 station-elements, so stations are read in batches. Times are the station's local standard time
all year (`dataTimeZone`, -8 in the lower 48, -9 in Alaska) without an offset, and values are in the element's
stored units (US: in, degF, mph). Missing hours, and elements a station lacks, are left out.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone

import httpx

from upslope.logging import get_logger
from upslope.stations.sources import StationListing, UpstreamStation, UpstreamValue

logger = get_logger(__name__)

BASE_URL = "https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1"
# AWDB refuses a request over 1000 station-elements
MAX_STATION_ELEMENTS = 1000
# Batches read at once: AWDB is slow (about 10 s a batch), but it's one public server
CONCURRENCY = 3
FEET = 0.3048
DATE_FORMAT = "%Y-%m-%d %H:%M"

# Display time zones by state: AWDB gives only a UTC offset. Idaho's SNOTEL sites are mostly in Mountain time.
STATE_TIMEZONES = {
    "AK": "America/Anchorage", "AZ": "America/Phoenix", "CA": "America/Los_Angeles", "CO": "America/Denver",
    "ID": "America/Boise", "MT": "America/Denver", "NM": "America/Denver", "NV": "America/Los_Angeles",
    "OR": "America/Los_Angeles", "SD": "America/Denver", "UT": "America/Denver", "WA": "America/Los_Angeles",
    "WY": "America/Denver",
}


class AwdbError(RuntimeError):
    """An AWDB request failed."""


class AwdbSource:
    """One AWDB network's active stations, in every state.

    Args:
        client: HTTP client (with a timeout).
        network: AWDB network code, e.g. `SNTL`.
        base_url: The API's root.
    """

    def __init__(self, client: httpx.AsyncClient, network: str, base_url: str = BASE_URL) -> None:
        self._client = client
        self._network = network
        self._base_url = base_url

    async def _get(self, path: str, params: dict[str, str]) -> list:
        try:
            response = await self._client.get(f"{self._base_url}/{path}", params=params)
        except httpx.HTTPError as e:
            raise AwdbError(f"AWDB {path}: {type(e).__name__}") from None
        if response.status_code != 200:
            raise AwdbError(f"AWDB {path}: HTTP {response.status_code} {response.text[:200]}")
        return response.json()

    async def stations(self) -> StationListing:
        data = await self._get("stations", {"stationTriplets": f"*:*:{self._network}", "activeOnly": "true"})
        return StationListing([_station(entry) for entry in data])

    async def observations(
        self, stations: Sequence[UpstreamStation], fields: Sequence[str], start: datetime, end: datetime
    ) -> list[UpstreamValue]:
        if not stations or not fields:
            return []
        per_batch = max(1, MAX_STATION_ELEMENTS // len(fields))
        batches = [stations[i : i + per_batch] for i in range(0, len(stations), per_batch)]
        offsets = {station.upstream_id: _offset(station) for station in stations}
        # the request's dates are local standard time; take the widest offset so every station's window is covered
        west = min(offsets.values(), default=timedelta(hours=-8))
        east = max(offsets.values(), default=timedelta(hours=-8))
        params = {
            "elements": ",".join(fields),
            "duration": "HOURLY",
            "beginDate": (start.astimezone(UTC) + west).strftime(DATE_FORMAT),
            "endDate": (end.astimezone(UTC) + east).strftime(DATE_FORMAT),
        }
        limit = asyncio.Semaphore(CONCURRENCY)

        async def read(batch: Sequence[UpstreamStation]) -> list:
            async with limit:
                triplets = ",".join(station.upstream_id for station in batch)
                return await self._get("data", {**params, "stationTriplets": triplets})

        responses = await asyncio.gather(*(read(batch) for batch in batches))
        start_s, end_s = int(start.timestamp()), int(end.timestamp())
        return [
            value
            for response in responses
            for value in parse_data(response, offsets)
            if start_s <= value.time <= end_s
        ]


def parse_data(data: list, offsets: dict[str, timedelta]) -> list[UpstreamValue]:
    """The values in a `/data` response, at UTC times (from each station's offset; -8 hours if it's unknown)."""
    values = []
    for entry in data:
        triplet = entry["stationTriplet"]
        offset = offsets.get(triplet, timedelta(hours=-8))
        for series in entry.get("data") or ():
            element = series["stationElement"]
            code, units = element["elementCode"], element["storedUnitCode"]
            for point in series.get("values") or ():
                value = point.get("value")
                if value is None:
                    continue
                local = datetime.strptime(point["date"], DATE_FORMAT).replace(tzinfo=timezone(offset))
                values.append(UpstreamValue(triplet, code, int(local.timestamp()), float(value), units))
    return values


def _offset(station: UpstreamStation) -> timedelta:
    hours = station.extra.get("utc_offset")
    return timedelta(hours=float(hours)) if isinstance(hours, (int, float)) else timedelta(hours=-8)


def _station(entry: dict) -> UpstreamStation:
    elevation = entry.get("elevation")
    state = entry.get("stateCode")
    return UpstreamStation(
        upstream_id=entry["stationTriplet"],
        name=entry["name"].strip(),
        lat=float(entry["latitude"]),
        lon=float(entry["longitude"]),
        elevation_m=None if elevation is None else round(float(elevation) * FEET, 1),
        timezone=STATE_TIMEZONES.get(state or ""),
        region=state,
        country="US",
        operator=entry.get("operator"),
        active=True,
        extra={"utc_offset": entry.get("dataTimeZone")},
    )
