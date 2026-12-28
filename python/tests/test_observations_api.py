"""The observations API (`/obs`) and the queries behind it, against observations stored in memory."""

import asyncio
from datetime import UTC, datetime

import pyarrow as pa
import pytest
from litestar.exceptions import ValidationException
from litestar.testing import TestClient

from upslope.clients.observations import ObservationStore, split_days
from upslope.cli import DEFAULT_CONFIG
from upslope.config import ForecastConfig, StationsConfig
from upslope.server.app import create_app
from upslope.server.observations import COLD_REVALIDATE, ObservationsCache, parse_time
from upslope.stations.normalize import SCHEMA
from upslope.stations.query import DayIndex, Series, build_series, hourly_axis, parts, summarize, views
from upslope.stations.spec import Sensor, Station, StationCatalog

HOUR = 3600
def _stations() -> StationsConfig:
    stations = ForecastConfig.load(DEFAULT_CONFIG).stations
    assert stations is not None
    return stations


STATIONS = _stations()


def now_hour() -> int:
    return int(datetime.now(UTC).timestamp()) // HOUR * HOUR


def sensor(variable: str, units: str) -> Sensor:
    return Sensor(variable, variable, units, variable)


BASE = Station("nwac-28", "Crystal Base", 46.93, -121.47, 1383.8, [
    sensor("air_temperature", "degC"), sensor("precipitation", "mm"), sensor("snow_depth", "m"),
], network="nwac", upstream_id="28", region="WA", country="US")
SUMMIT = Station("nwac-29", "Crystal Summit", 46.94, -121.50, 2081.8, [
    sensor("air_temperature", "degC"), sensor("wind_speed", "m s-1"), sensor("wind_gust", "m s-1"),
], network="nwac", upstream_id="29", region="WA", country="US")
SNOTEL = Station("snotel-679-wa", "Paradise", 46.78, -121.75, 1563.0, [sensor("snow_water_equivalent", "mm")],
                 network="snotel", upstream_id="679:WA:SNTL", region="WA", country="US")


def table(rows: list[tuple[str, str, int, float, str | None]]) -> pa.Table:
    rows = sorted(rows, key=lambda r: (r[0], r[1], r[2]))
    return pa.table({name: [r[i] for r in rows] for i, name in enumerate(SCHEMA.names)}, schema=SCHEMA)


def seed(storage, end: int) -> None:
    """24 hours ending at `end` for Crystal Base and Summit, and a SNOTEL station."""
    store = ObservationStore(storage)
    nwac, snotel = [], []
    for i in range(24):
        t = end - (23 - i) * HOUR
        nwac += [
            ("nwac-28", "air_temperature", t, -5.0 + i * 0.5, None),
            ("nwac-28", "precipitation", t, 1.0, None),
            ("nwac-28", "snow_depth", t, 1.0 + i * 0.01, None),
            ("nwac-29", "air_temperature", t, -8.0, None),
            ("nwac-29", "wind_speed", t, 5.0, None),
            ("nwac-29", "wind_gust", t, 40.0 if i == 5 else 10.0, "range" if i == 20 else None),
        ]
        snotel.append(("snotel-679-wa", "snow_water_equivalent", t, 300.0 + i, None))
    for network, rows in (("nwac", nwac), ("snotel", snotel)):
        for day, part in split_days(table(rows)).items():
            store.merge_day(network, day, part)
    store.write_catalog(StationCatalog([BASE, SUMMIT, SNOTEL], datetime.now(UTC)))


@pytest.fixture
def client(memory_storage, public_storage, tmp_path):
    seed(memory_storage, now_hour())
    app = create_app(storage=memory_storage, public_storage=public_storage, webapp_dist=tmp_path, admin_token="secret")
    with TestClient(app) as client:
        yield client


# --- queries


def test_views_take_their_stations_sensors_with_labels() -> None:
    crystal = next(view for view in views(STATIONS, [BASE, SUMMIT]) if view.id == "crystal")
    assert crystal.kind == "view" and crystal.stations == ["nwac-28", "nwac-29"]
    # grouped by variable in the config's order, so the two temperatures sit together; Green Valley isn't in the
    # catalog
    assert [s.id for s in crystal.sensors] == [
        "air_temperature@base", "air_temperature@summit", "wind_speed@summit", "wind_gust@summit",
        "precipitation@base", "snow_depth@base",
    ]
    summit_temp = crystal.sensors[1]
    assert (summit_temp.station, summit_temp.label, summit_temp.elevation_m) == ("nwac-29", "Summit", 2081.8)
    assert [p.station for p in parts(crystal)][:2] == ["nwac-28", "nwac-29"]


def test_a_view_without_stations_is_left_out() -> None:
    assert [view.id for view in views(STATIONS, [SNOTEL])] == []


def test_series_fill_an_hourly_axis_across_days() -> None:
    midnight = int(datetime(2026, 12, 28, tzinfo=UTC).timestamp())
    days = {d: DayIndex(t) for d, t in split_days(table([
        ("nwac-28", "air_temperature", midnight - HOUR, 1.0, None),
        ("nwac-28", "air_temperature", midnight + HOUR, 3.0, "range"),
    ])).items()}
    times = hourly_axis(midnight - HOUR, midnight + HOUR)
    series = build_series(BASE, parts(BASE)[:1], times, lambda network, day: days.get(day), {"nwac": "NWAC"})
    assert series.times == [midnight - HOUR, midnight, midnight + HOUR]
    assert series.series == {"air_temperature": [1.0, None, 3.0]}
    assert series.flags == {"air_temperature": {"2": "range"}}
    assert series.attribution == ["NWAC"]


def test_summaries_follow_each_variables_kind() -> None:
    times = [0, HOUR, 2 * HOUR]
    series = Series("x", times, {
        "air_temperature": [-2.0, 1.0, 0.5],
        "precipitation": [1.0, None, 2.5],
        "wind_gust": [10.0, 99.0, 20.0],
        "snow_depth": [None, None, None],
    }, {}, flags={"wind_gust": {"1": "range"}})
    kinds = {v.id: v.kind for v in STATIONS.variables}
    summary = summarize(series, kinds, {k: k for k in series.series})
    temp = summary["air_temperature"]
    assert (temp.latest, temp.latest_time, temp.min, temp.max, temp.change, temp.total) == (0.5, 2 * HOUR, -2.0, 1.0, 2.5, None)
    assert (summary["precipitation"].total, summary["precipitation"].count) == (3.5, 2)
    assert (summary["wind_gust"].max, summary["wind_gust"].min) == (20.0, None)  # the flagged 99 is left out
    assert summary["snow_depth"].count == 0 and summary["snow_depth"].latest is None


def test_parse_time() -> None:
    assert parse_time("1798473600", "start") == 1798473600
    assert parse_time("2026-12-28T15:00Z", "start") == int(datetime(2026, 12, 28, 15, tzinfo=UTC).timestamp())
    assert parse_time("2026-12-28T07:00:00-08:00", "start") == int(datetime(2026, 12, 28, 15, tzinfo=UTC).timestamp())
    assert parse_time(None, "start") is None
    for bad in ("--123", "1-2", "12abc", "99999999999999999999", "-99999999999999999999", "9999-12-31T23:59:59-23:59"):
        with pytest.raises(ValidationException):
            parse_time(bad, "start")


# --- the API


def test_variables_and_networks(client) -> None:
    body = client.get("/obs/variables").json()
    assert body["variables"][0] == {
        "id": "air_temperature", "name": "Air temperature", "units": "degC", "kind": "instant",
        "forecast": "temperature_2m", "valid": [-60.0, 50.0],
    }
    assert [n["id"] for n in body["networks"]] == ["nwac", "snotel"]


def test_stations_lists_stations_and_views_with_filters(client) -> None:
    ids = [s["id"] for s in client.get("/obs/stations").json()["stations"]]
    assert ids[:3] == ["nwac-28", "nwac-29", "snotel-679-wa"] and "crystal" in ids
    assert [s["id"] for s in client.get("/obs/stations", params={"network": "snotel"}).json()["stations"]] == ["snotel-679-wa"]
    assert "nwac-28" not in [s["id"] for s in client.get("/obs/stations", params={"kind": "view"}).json()["stations"]]
    assert [s["id"] for s in client.get("/obs/stations", params={"q": "crystal summit"}).json()["stations"]] == ["nwac-29"]
    assert [s["id"] for s in client.get("/obs/stations", params={"bbox": "-121.6,46.9,-121.4,47"}).json()["stations"]][:2] == [
        "nwac-28", "nwac-29"]


def test_stations_as_geojson(client) -> None:
    response = client.get("/obs/stations", params={"format": "geojson", "network": "nwac"})
    assert response.headers["content-type"].startswith("application/geo+json")
    feature = response.json()["features"][0]
    assert feature["geometry"] == {"type": "Point", "coordinates": [-121.47, 46.93]}
    assert feature["properties"]["name"] == "Crystal Base" and "lat" not in feature["properties"]


def test_one_station_and_unknown_ones(client) -> None:
    assert client.get("/obs/stations/crystal").json()["kind"] == "view"
    assert client.get("/obs/stations/nwac-404").status_code == 404
    assert client.get("/obs/stations/nwac-404/timeseries").status_code == 404


def test_timeseries_defaults_to_the_last_72_hours(client) -> None:
    response = client.get("/obs/stations/nwac-28/timeseries")
    assert response.status_code == 200 and response.headers["cache-control"] == "public, max-age=60"
    body = response.json()
    end = now_hour()
    assert body["times"][-1] == end and len(body["times"]) == 73
    assert body["series"]["air_temperature"][-1] == 6.5 and body["series"]["air_temperature"][0] is None
    assert body["units"] == {"air_temperature": "degC", "precipitation": "mm", "snow_depth": "m"}
    assert body["attribution"] == ["Northwest Avalanche Center"]


def test_a_views_timeseries_and_a_choice_of_variables(client) -> None:
    end = now_hour()
    body = client.get("/obs/stations/crystal/timeseries", params={
        "start": end - 2 * HOUR, "end": end, "variables": "air_temperature,wind_gust@summit"}).json()
    assert list(body["series"]) == ["air_temperature@base", "air_temperature@summit", "wind_gust@summit"]
    assert body["series"]["air_temperature@summit"] == [-8.0, -8.0, -8.0]
    assert body["flags"] == {}


def test_timeseries_as_csv(client) -> None:
    end = now_hour()
    response = client.get("/obs/stations/snotel-679-wa/timeseries", params={"start": end - HOUR, "end": end, "format": "csv"})
    assert response.headers["content-type"].startswith("text/csv")
    assert response.headers["x-data-attribution"] == "USDA NRCS National Water and Climate Center"
    lines = response.text.strip().splitlines()
    assert lines[0] == "time,snow_water_equivalent (mm)"
    assert lines[-1].endswith(",323") and lines[-1].startswith(datetime.fromtimestamp(end, UTC).strftime("%Y-%m-%dT%H:%MZ"))


def test_timeseries_rejects_bad_ranges(client) -> None:
    assert client.get("/obs/stations/nwac-28/timeseries", params={"start": "2026-12-28", "end": "2026-12-01"}).status_code == 400
    assert client.get("/obs/stations/nwac-28/timeseries", params={"start": "2026-01-01", "end": "2026-12-01"}).status_code == 400
    assert client.get("/obs/stations/nwac-28/timeseries", params={"start": "yesterday"}).status_code == 400


def test_latest_summarizes_every_station(client) -> None:
    body = client.get("/obs/latest", params={"hours": 24}).json()
    by_id = {s["id"]: s for s in body["stations"]}
    base = by_id["nwac-28"]["summary"]
    assert base["precipitation"]["total"] == 24.0
    assert base["snow_depth"]["change"] == pytest.approx(0.23)
    assert base["air_temperature"]["latest"] == 6.5
    summit = by_id["crystal"]["summary"]
    assert summit["wind_gust@summit"]["max"] == 40.0
    assert client.get("/obs/latest", params={"ids": "nwac-28,nope"}).status_code == 404
    assert [s["id"] for s in client.get("/obs/latest", params={"network": "snotel"}).json()["stations"]] == ["snotel-679-wa"]


def test_status_and_the_frontend_leaves_obs_alone(client) -> None:
    assert client.get("/obs/status").json() is None  # the stations loop hasn't written one
    assert client.get("/obs/nothing-here").status_code == 404


def test_older_days_are_read_on_request(memory_storage) -> None:
    old = int(datetime(2026, 1, 1, 12, tzinfo=UTC).timestamp())
    store = ObservationStore(memory_storage)
    for day, part in split_days(table([("nwac-28", "air_temperature", old, 2.0, None)])).items():
        store.merge_day("nwac", day, part)
    store.write_catalog(StationCatalog([BASE], datetime.now(UTC)))
    cache = ObservationsCache(store, STATIONS)

    async def run():
        await cache.refresh()
        return await cache.series(BASE, parts(BASE)[:1], old - HOUR, old)

    assert asyncio.run(run()).series["air_temperature"] == [None, 2.0]


def test_older_days_in_memory_are_read_again_once_stale(memory_storage) -> None:
    old = int(datetime(2026, 1, 1, 12, tzinfo=UTC).timestamp())
    store = ObservationStore(memory_storage)

    def write(value: float) -> None:
        for day, part in split_days(table([("nwac-28", "air_temperature", old, value, None)])).items():
            store.merge_day("nwac", day, part)

    write(2.0)
    store.write_catalog(StationCatalog([BASE], datetime.now(UTC)))
    clock = [datetime.now(UTC)]
    cache = ObservationsCache(store, STATIONS, now=lambda: clock[0])

    async def read() -> float | None:
        return (await cache.series(BASE, parts(BASE)[:1], old, old)).series["air_temperature"][0]

    async def run() -> list[float | None]:
        await cache.refresh()
        first = await read()
        write(3.0)  # a backfill revises the day
        soon = await read()
        clock[0] += COLD_REVALIDATE
        return [first, soon, await read()]

    assert asyncio.run(run()) == [2.0, 2.0, 3.0]


def test_refresh_picks_up_new_values(memory_storage) -> None:
    end = now_hour()
    seed(memory_storage, end - HOUR)
    cache = ObservationsCache(ObservationStore(memory_storage), STATIONS)
    asyncio.run(cache.refresh())
    assert cache.summaries(24)["nwac-28"]["air_temperature"].latest_time == end - HOUR
    seed(memory_storage, end)
    asyncio.run(cache.refresh())
    assert cache.summaries(24)["nwac-28"]["air_temperature"].latest_time == end
    assert cache.station("nwac-28") is not None and cache.station("crystal") is not None
