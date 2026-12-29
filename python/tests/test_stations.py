"""Weather station observations: config, sources, normalization, storage and the stations loop."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pyarrow as pa
import pytest
import yaml

from upslope.archive.conversions import convert_units
from upslope.cli import DEFAULT_CONFIG
from upslope.clients.observations import ObservationStore, merge, split_days
from upslope.config import AwdbSourceConfig, ConfigError, ForecastConfig, StationsConfig
from upslope.stations.loop import StationsLoop
from upslope.stations.normalize import SCHEMA, increments, normalize, station_id
from upslope.stations.sources import ListedStation, StationListing, UpstreamStation, UpstreamValue, build_source
from upslope.stations.sources.awdb import AwdbSource
from upslope.stations.sources.snowobs import SnowobsError, SnowobsSource

FIXTURES = Path(__file__).parent / "fixtures/stations"
NOW = datetime(2026, 12, 28, 15, 5, tzinfo=UTC)
HOUR = 3600


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(scope="module")
def stations_config() -> StationsConfig:
    stations = ForecastConfig.load(DEFAULT_CONFIG).stations
    assert stations is not None
    return stations


def raw_config(**stations) -> dict:
    data = yaml.safe_load(DEFAULT_CONFIG.read_text())
    data["stations"] = {**data["stations"], **stations}
    return data


# --- config


def test_the_config_has_networks_and_views(stations_config) -> None:
    assert [n.id for n in stations_config.networks] == ["nwac", "snotel"]
    precipitation = stations_config.network("snotel").variables["precipitation"]
    assert (precipitation.field, precipitation.derive) == ("PREC", "increments")
    crystal = stations_config.view("crystal")
    assert [s.key for s in crystal.sensors] == ["base", "green-valley", "summit"]


def test_config_rejects_unknown_variables_and_networks() -> None:
    data = raw_config()
    data["stations"]["networks"]["nwac"]["variables"]["visibility"] = "vis"
    with pytest.raises(ConfigError, match="visibility aren't observed variables"):
        ForecastConfig.from_dict(data)
    data = raw_config(views={"x": {"name": "X", "sensors": [{"station": "mesowest-kslc", "label": "A"}]}})
    with pytest.raises(ConfigError, match="isn't in one of the networks"):
        ForecastConfig.from_dict(data)
    data = raw_config(views={"x": {"name": "X", "sensors": [{"station": "nwac-1", "label": "A"}, {"station": "nwac-2", "label": "a"}]}})
    with pytest.raises(ConfigError, match="labels must be distinct"):
        ForecastConfig.from_dict(data)


def test_increments_need_a_sum_variable() -> None:
    data = raw_config()
    data["stations"]["networks"]["snotel"]["variables"]["snow_depth"] = {"field": "SNWD", "derive": "increments"}
    with pytest.raises(ConfigError, match="increments give a sum"):
        ForecastConfig.from_dict(data)


def test_forecast_links_must_be_forecast_variables() -> None:
    data = raw_config()
    data["stations"]["variables"]["pressure"]["forecast"] = "pressure_station"
    with pytest.raises(ConfigError, match="isn't one of the variables"):
        ForecastConfig.from_dict(data)


def test_us_units_convert() -> None:
    assert convert_units(pa.array([32.0, 212.0]).to_numpy(), "fahrenheit", "degC").tolist() == [0.0, 100.0]
    assert convert_units(pa.array([1.0]).to_numpy(), "inches", "mm").tolist() == [25.4]
    assert convert_units(pa.array([10.0]).to_numpy(), "mph", "m s-1").tolist() == pytest.approx([4.4704])
    assert convert_units(pa.array([1013.0]).to_numpy(), "millibar", "hPa").tolist() == [1013.0]


# --- sources


def mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_snowobs_lists_its_sources_stations_and_reads_records() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/current/"):
            return httpx.Response(200, json=fixture("snowobs_current.json"))
        return httpx.Response(200, json=fixture("snowobs_timeseries.json"))

    async def run():
        async with mock_client(handler) as client:
            source = SnowobsSource(client, "secret", "nwac")
            listing = await source.stations()
            values = await source.observations(listing.stations, ["air_temp", "snow_depth"], NOW - timedelta(hours=6), NOW)
            return listing, values

    listing, values = asyncio.run(run())
    stations = listing.stations
    assert [s.upstream_id for s in stations] == ["28", "29", "45"]
    # the snotel entry is another source's: an AWDB station the token tracks too
    assert listing.elsewhere == [ListedStation(AwdbSourceConfig(network="SNTL"), "1011:WA:SNTL")]
    crystal = stations[0]
    assert (crystal.name, crystal.elevation_m, crystal.region, crystal.operator) == ("Crystal Base", 1383.8, "WA", "Crystal Mt. Ski Area")
    timeseries = requests[1].url.params
    assert timeseries["stid"] == "28,29,45" and timeseries["source"] == "nwac" and timeseries["token"] == "secret"
    assert timeseries["start_date"] == "202612280905" and timeseries["end_date"] == "202612281505"
    first = values[0]
    assert (first.upstream_id, first.field, first.value, first.units) == ("28", "air_temp", 23.0, "fahrenheit")
    assert first.time == int(datetime(2026, 12, 27, 15, tzinfo=UTC).timestamp())
    assert len(values) == 12


def test_snowobs_drops_logger_missing_codes() -> None:
    from upslope.stations.sources.snowobs import parse_timeseries

    data = {
        "UNITS": {"wind_direction": "degrees"},
        "STATION": [{"stid": "45", "source": "nwac", "observations": [
            {"date_time": "2026-12-28T14:00:00Z", "wind_direction": -7999},
            {"date_time": "2026-12-28T15:00:00Z", "wind_direction": 270},
        ]}],
    }
    assert [v.value for v in parse_timeseries(data, ["wind_direction"], "nwac")] == [270.0]


def test_snowobs_errors_never_carry_the_token() -> None:
    async def run():
        async with mock_client(lambda request: httpx.Response(401, json={"detail": "nope"})) as client:
            await SnowobsSource(client, "secret-token", "nwac").stations()

    with pytest.raises(SnowobsError) as raised:
        asyncio.run(run())
    assert "secret-token" not in str(raised.value) and "401" in str(raised.value)


def test_without_a_token_snowobs_checks_fail_and_say_why(monkeypatch, memory_storage, stations_config) -> None:
    monkeypatch.delenv("SNOWOBS_TOKEN", raising=False)
    nwac = build_source(stations_config.network("nwac"), httpx.AsyncClient())
    loop = loop_with(memory_storage, stations_config, {"nwac": nwac, "snotel": FakeSource([station("679:WA:SNTL")])})
    status = asyncio.run(loop.run_check())
    assert [(n.id, n.state, n.error) for n in status.networks] == [("nwac", "failed", "SNOWOBS_TOKEN isn't set"), ("snotel", "ok", None)]


def test_awdb_batches_stations_and_reads_local_standard_time() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/stations"):
            return httpx.Response(200, json=fixture("awdb_stations.json"))
        return httpx.Response(200, json=fixture("awdb_data.json"))

    async def run():
        async with mock_client(handler) as client:
            source = AwdbSource(client, "SNTL")
            stations = (await source.stations()).stations
            window = (datetime(2026, 12, 27, 14, tzinfo=UTC), datetime(2026, 12, 28, 14, tzinfo=UTC))
            return stations, await source.observations(stations, ["PREC", "SNWD", "TOBS", "WTEQ"], *window)

    stations, values = asyncio.run(run())
    assert [s.upstream_id for s in stations] == ["679:WA:SNTL", "1267:AK:SNTL"]
    assert stations[0].timezone == "America/Los_Angeles" and stations[1].timezone == "America/Anchorage"
    assert requests[0].url.params["stationTriplets"] == "*:*:SNTL"
    data = requests[1].url.params
    assert data["stationTriplets"] == "679:WA:SNTL,1267:AK:SNTL" and data["duration"] == "HOURLY"
    # the window in local standard time: Alaska's -9 hours for the start, the lower 48's -8 for the end
    assert (data["beginDate"], data["endDate"]) == ("2026-12-27 05:00", "2026-12-28 06:00")
    prec = [v for v in values if v.field == "PREC"]
    # 07:00 PST is 15:00 UTC
    assert prec[0].time == int(datetime(2026, 12, 27, 15, tzinfo=UTC).timestamp())
    assert (prec[0].value, prec[0].units) == (35.8, "in")


def test_awdb_keeps_each_request_under_its_station_element_limit() -> None:
    triplets: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        triplets.append(len(request.url.params["stationTriplets"].split(",")))
        return httpx.Response(200, json=[])

    stations = [UpstreamStation(f"{i}:WA:SNTL", "S", 47, -121, None, extra={"utc_offset": -8}) for i in range(250)]

    async def run():
        async with mock_client(handler) as client:
            await AwdbSource(client, "SNTL").observations(stations, [f"E{i}" for i in range(9)], NOW - timedelta(hours=1), NOW)

    asyncio.run(run())
    assert sorted(triplets) == [28, 111, 111] and max(triplets) * 9 <= 1000


# --- normalization


def value(upstream_id: str, field: str, hour: int, number: float, units: str, minutes: int = 0) -> UpstreamValue:
    return UpstreamValue(upstream_id, field, hour * HOUR + minutes * 60, number, units)


def test_station_ids() -> None:
    assert station_id("nwac", "28") == "nwac-28"
    assert station_id("snotel", "679:WA:SNTL") == "snotel-679-wa"


def test_normalize_converts_units_snaps_to_the_hour_and_flags_ranges(stations_config) -> None:
    network = stations_config.network("nwac")
    table = normalize(network, stations_config, [
        value("28", "air_temp", 10, 32, "fahrenheit"),
        value("28", "air_temp", 11, 212, "fahrenheit", minutes=4),  # on 11:00, and too hot
        value("28", "air_temp", 12, 14, "fahrenheit", minutes=30),  # nowhere near an hour: left out
        value("28", "snow_depth", 10, 57, "inches"),
        value("28", "battery_voltage", 10, 13, "volt"),  # not an observed variable
    ])
    assert table.schema == SCHEMA
    rows = table.to_pylist()
    assert [(r["sensor"], r["time"] // HOUR, round(r["value"], 3), r["flag"]) for r in rows] == [
        ("air_temperature", 10, 0.0, None),
        ("air_temperature", 11, 100.0, "range"),
        ("snow_depth", 10, 1.448, None),
    ]
    assert {r["station"] for r in rows} == {"nwac-28"}


def test_increments_ignore_gauge_jitter_and_resets() -> None:
    hours = [h * HOUR for h in (0, 1, 2, 3, 4, 6, 7, 8)]
    totals = [100.0, 102.5, 102.0, 102.5, 104.0, 105.0, 0.0, 1.0]
    out_hours, amounts = increments(pa.array(hours).to_numpy(), pa.array(totals).to_numpy())
    # 1: +2.5; 2: a dip; 3: back to the peak, not new; 4: +1.5; 6: no total at 5; 7: reset (unknown); 8: +1 since
    assert [h // HOUR for h in out_hours.tolist()] == [1, 2, 3, 4, 8]
    assert amounts.tolist() == [2.5, 0.0, 0.0, 1.5, 1.0]


def test_snotel_precipitation_is_hourly_amounts(stations_config) -> None:
    network = stations_config.network("snotel")
    table = normalize(network, stations_config, [
        value("679:WA:SNTL", "PREC", 0, 35.8, "in"),
        value("679:WA:SNTL", "PREC", 1, 35.9, "in"),
    ])
    rows = table.to_pylist()
    assert [(r["station"], r["sensor"], r["time"]) for r in rows] == [("snotel-679-wa", "precipitation", HOUR)]
    assert rows[0]["value"] == pytest.approx(2.54, abs=1e-4)


# --- storage


def rows(*entries: tuple[str, str, int, float]) -> pa.Table:
    return pa.table(
        {
            "station": [e[0] for e in entries],
            "sensor": [e[1] for e in entries],
            "time": [e[2] for e in entries],
            "value": pa.array([e[3] for e in entries], pa.float32()),
            "flag": pa.array([None] * len(entries), pa.string()),
        },
        schema=SCHEMA,
    )


def test_merge_replaces_the_same_hour_and_keeps_the_rest() -> None:
    existing = rows(("a", "t", 2 * HOUR, 1.0), ("a", "t", HOUR, 0.0), ("b", "t", HOUR, 5.0))
    new = rows(("a", "t", 2 * HOUR, 2.0), ("a", "t", 3 * HOUR, 3.0))
    merged = merge(existing, new).to_pylist()
    assert [(r["station"], r["time"] // HOUR, r["value"]) for r in merged] == [
        ("a", 1, 0.0), ("a", 2, 2.0), ("a", 3, 3.0), ("b", 1, 5.0),
    ]


def test_days_are_stored_apart(memory_storage) -> None:
    store = ObservationStore(memory_storage)
    midnight = int(datetime(2026, 12, 28, tzinfo=UTC).timestamp())
    table = rows(("a", "t", midnight - HOUR, 1.0), ("a", "t", midnight, 2.0))
    days = split_days(table)
    for when, part in days.items():
        store.merge_day("nwac", when, part)
    assert memory_storage.list_keys("observations/hourly/nwac/") == [
        "observations/hourly/nwac/2026/2026-12-27.parquet",
        "observations/hourly/nwac/2026/2026-12-28.parquet",
    ]
    today, etag = store.read_day("nwac", max(days))
    assert today is not None and today.to_pylist()[0]["value"] == 2.0
    assert store.read_day("nwac", max(days), if_none_match=etag) == (None, etag)


# --- the loop


class FakeSource:
    def __init__(
        self,
        stations: list[UpstreamStation],
        values: list[UpstreamValue] | None = None,
        error: Exception | None = None,
        elsewhere: list[ListedStation] | None = None,
    ):
        self._stations = stations
        self.values = values or []
        self.error = error
        self.elsewhere = elsewhere or []
        self.windows: list[tuple[datetime, datetime]] = []

    async def stations(self) -> StationListing:
        if self.error:
            raise self.error
        return StationListing(self._stations, self.elsewhere)

    async def observations(self, stations: Sequence[UpstreamStation], fields: Sequence[str], start: datetime, end: datetime):
        self.windows.append((start, end))
        return [v for v in self.values if v.field in fields]


def station(upstream_id: str, name: str = "Station") -> UpstreamStation:
    return UpstreamStation(upstream_id, name, 47.0, -121.0, 1000.0, "America/Los_Angeles", "WA", "US")


def loop_with(memory_storage, stations_config, sources: dict) -> StationsLoop:
    return StationsLoop(stations_config, ObservationStore(memory_storage), sources, now=lambda: NOW)


def test_a_check_stores_values_catalog_and_status(memory_storage, stations_config) -> None:
    hour = int(NOW.timestamp()) // HOUR
    nwac = FakeSource([station("28", "Crystal Base"), station("29", "Crystal Summit")], [
        value("28", "air_temp", hour - 1, 23, "fahrenheit"),
        value("28", "air_temp", hour, 25, "fahrenheit"),
        value("29", "wind_speed", hour, 10, "mph"),
    ])
    snotel = FakeSource([station("679:WA:SNTL", "Paradise")], [value("679:WA:SNTL", "WTEQ", hour, 10, "in")])
    loop = loop_with(memory_storage, stations_config, {"nwac": nwac, "snotel": snotel})
    status = asyncio.run(loop.run_check())

    assert [(n.id, n.state, n.stations, n.values) for n in status.networks] == [("nwac", "ok", 2, 3), ("snotel", "ok", 1, 1)]
    assert nwac.windows == [(NOW - timedelta(hours=6), NOW)]
    store = ObservationStore(memory_storage)
    catalog, _ = store.read_catalog()
    stored_status = store.read_status()
    assert catalog is not None and stored_status is not None
    assert [(s.id, [x.id for x in s.sensors]) for s in catalog.stations] == [
        ("nwac-28", ["air_temperature"]), ("nwac-29", ["wind_speed"]), ("snotel-679-wa", ["snow_water_equivalent"]),
    ]
    assert catalog.stations[0].last_obs == hour * HOUR
    assert stored_status.networks[0].newest_obs == hour * HOUR


def test_a_failing_network_doesnt_stop_the_others(memory_storage, stations_config) -> None:
    hour = int(NOW.timestamp()) // HOUR
    good = FakeSource([station("679:WA:SNTL")], [value("679:WA:SNTL", "TOBS", hour, 30, "degF")])
    bad = FakeSource([], error=RuntimeError("snowobs station/data/current/: HTTP 502"))
    loop = loop_with(memory_storage, stations_config, {"nwac": bad, "snotel": good})
    asyncio.run(loop.run_check())
    status = asyncio.run(loop.run_check())
    nwac, snotel = status.networks
    assert (nwac.state, nwac.consecutive_failures, nwac.error) == ("failed", 2, "snowobs station/data/current/: HTTP 502")
    assert (snotel.state, snotel.consecutive_failures) == ("ok", 0)


def test_a_one_shot_check_carries_on_the_stored_status(memory_storage, stations_config) -> None:
    hour = int(NOW.timestamp()) // HOUR
    good = FakeSource([station("679:WA:SNTL")], [value("679:WA:SNTL", "TOBS", hour, 30, "degF")])
    bad = FakeSource([], error=RuntimeError("HTTP 502"))
    asyncio.run(loop_with(memory_storage, stations_config, {"nwac": bad, "snotel": good}).run_check())
    # a new loop, as `upslope stations` makes: one network checked, the other's history kept
    status = asyncio.run(loop_with(memory_storage, stations_config, {"nwac": bad, "snotel": good}).run_check(["nwac"]))
    nwac, snotel = status.networks
    assert (nwac.id, nwac.consecutive_failures) == ("nwac", 2)
    assert (snotel.id, snotel.state, snotel.last_success_at) == ("snotel", "ok", NOW)


def test_quiet_sensors_and_dropped_stations_stay_in_the_catalog(memory_storage, stations_config) -> None:
    hour = int(NOW.timestamp()) // HOUR
    nwac = FakeSource([station("28"), station("29")], [value("28", "air_temp", hour, 25, "fahrenheit")])
    loop = loop_with(memory_storage, stations_config, {"nwac": nwac, "snotel": FakeSource([])})
    asyncio.run(loop.run_check(["nwac"]))
    later = loop_with(memory_storage, stations_config, {"nwac": FakeSource([station("28")]), "snotel": FakeSource([])})
    later.now = lambda: NOW + timedelta(days=2)  # nothing stored in the window: the sensor is remembered
    asyncio.run(later.run_check(["nwac"]))
    assert later.catalog is not None
    catalog = {s.id: s for s in later.catalog.stations}
    assert [x.id for x in catalog["nwac-28"].sensors] == ["air_temperature"]
    assert catalog["nwac-28"].active and not catalog["nwac-29"].active


def test_stations_another_network_lists_are_marked_until_it_stops(memory_storage, stations_config) -> None:
    sntl = AwdbSourceConfig(network="SNTL")
    snotel = FakeSource([station("679:WA:SNTL"), station("1011:WA:SNTL")])
    nwac = FakeSource([station("28")], elsewhere=[ListedStation(sntl, "1011:WA:SNTL")])
    loop = loop_with(memory_storage, stations_config, {"nwac": nwac, "snotel": snotel})
    asyncio.run(loop.run_check())  # the first check: NWAC's list is read before SNOTEL's stations are in
    assert loop.catalog is not None
    assert {s.id: s.listed_by for s in loop.catalog.stations} == {
        "nwac-28": [], "snotel-679-wa": [], "snotel-1011-wa": ["nwac"],
    }
    # SNOTEL's own check keeps the mark; NWAC's next list, without the station, drops it
    asyncio.run(loop.run_check(["snotel"]))
    assert {s.id: s.listed_by for s in loop.catalog.stations}["snotel-1011-wa"] == ["nwac"]
    nwac.elsewhere = []
    asyncio.run(loop.run_check(["nwac"]))
    assert {s.id: s.listed_by for s in loop.catalog.stations}["snotel-1011-wa"] == []


def test_a_backfill_reads_further_back(memory_storage, stations_config) -> None:
    nwac = FakeSource([station("28")])
    loop = loop_with(memory_storage, stations_config, {"nwac": nwac, "snotel": FakeSource([])})
    asyncio.run(loop.run_check(["nwac"], lookback=timedelta(days=3)))
    assert nwac.windows == [(NOW - timedelta(days=3), NOW)]
