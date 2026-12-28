"""Answering questions about stored observations: a station's (or view's) hourly series and its summary.

The server keeps recent day files in memory as `DayIndex`es and builds responses from them; these functions don't
touch storage, so they're tested with tables built in memory.
"""

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pyarrow as pa
from attrs import define, evolve, field

from upslope.config import StationsConfig
from upslope.stations.spec import Sensor, Station

HOUR = 3600


class DayIndex:
    """One day file, indexed by station and sensor (its rows are sorted by station, sensor and time).

    Args:
        table: The day's rows (`upslope.stations.normalize.SCHEMA`).
    """

    def __init__(self, table: pa.Table) -> None:
        self.rows = table.num_rows
        self._time = table["time"].to_numpy()
        self._value = table["value"].to_numpy(zero_copy_only=False).astype(np.float32)
        flags = table["flag"].to_pylist()
        self._flags = {i: flag for i, flag in enumerate(flags) if flag is not None}
        stations = table["station"].to_pylist()
        sensors = table["sensor"].to_pylist()
        self._groups: dict[str, dict[str, tuple[int, int]]] = {}
        start = 0
        for i in range(1, self.rows + 1):
            if i == self.rows or stations[i] != stations[start] or sensors[i] != sensors[start]:
                self._groups.setdefault(stations[start], {})[sensors[start]] = (start, i)
                start = i

    def get(self, station: str, sensor: str) -> tuple[np.ndarray, np.ndarray, dict[int, str]] | None:
        """A sensor's times, values and flags (by position in them) on this day; None if it has none."""
        span = self._groups.get(station, {}).get(sensor)
        if span is None:
            return None
        lo, hi = span
        flags = {i - lo: flag for i, flag in self._flags.items() if lo <= i < hi} if self._flags else {}
        return self._time[lo:hi], self._value[lo:hi], flags


@define
class Part:
    """Where one of a station's (or view's) sensors comes from.

    Attributes:
        sensor: The sensor as served (in a view, `<variable>@<label>`).
        station: The station that has it.
        network: That station's network.
        source: Its id at that station.
    """

    sensor: Sensor
    station: str
    network: str
    source: str


@define
class Series:
    """A station's hourly values, as `/obs/stations/{id}/timeseries` serves them.

    Attributes:
        station: The station's (or view's) id.
        times: The hourly axis, Unix seconds.
        series: Sensor id -> a value or None per time.
        units: Sensor id -> its units.
        flags: Sensor id -> position in `times` (as a string, for JSON) -> why the value looks wrong.
        attribution: Credit for the data.
    """

    station: str
    times: list[int]
    series: dict[str, list[float | None]]
    units: dict[str, str]
    flags: dict[str, dict[str, str]] = field(factory=dict)
    attribution: list[str] = field(factory=list)


@define
class SensorSummary:
    """A sensor's values over a window (only those not flagged), by what its variable is.

    Attributes:
        latest: The newest value.
        latest_time: Its time, Unix seconds.
        count: How many hours had a value.
        min: Instant and mean variables: the lowest.
        max: The highest (for a `max` variable, e.g. gusts, the peak).
        change: Instant variables: the newest value less the oldest (e.g. how much snow depth changed).
        total: `sum` variables: the window's total (e.g. 24-hour precipitation).
    """

    latest: float | None = None
    latest_time: int | None = None
    count: int = 0
    min: float | None = None
    max: float | None = None
    change: float | None = None
    total: float | None = None


def views(config: StationsConfig, catalog: Sequence[Station]) -> list[Station]:
    """The config's views as stations, from the catalog's stations; a view none of whose stations is in the
    catalog yet is left out, and a part whose station is missing is skipped."""
    by_id = {station.id: station for station in catalog}
    out = []
    for view in config.views:
        sensors: list[Sensor] = []
        members: list[Station] = []
        for part in view.sensors:
            station = by_id.get(part.station)
            if station is None:
                continue
            members.append(station)
            wanted = set(part.variables) if part.variables is not None else None
            for sensor in station.sensors:
                if wanted is None or sensor.variable in wanted:
                    sensors.append(evolve(sensor, id=f"{sensor.id}@{part.key}", station=station.id, label=part.label,
                                          elevation_m=station.elevation_m))
        if not members:
            continue
        first = members[0]
        last = [station.last_obs for station in members if station.last_obs is not None]
        out.append(
            Station(
                id=view.id,
                name=view.name,
                lat=first.lat,
                lon=first.lon,
                elevation_m=first.elevation_m,
                sensors=_ordered(sensors, config),
                kind="view",
                timezone=first.timezone,
                region=first.region,
                country=first.country,
                active=any(station.active for station in members),
                last_obs=max(last) if last else None,
                stations=[station.id for station in members],
            )
        )
    return out


def _ordered(sensors: list[Sensor], config: StationsConfig) -> list[Sensor]:
    """Sensors grouped by variable, in the config's order, so like columns sit together."""
    order = {variable.id: i for i, variable in enumerate(config.variables)}
    return sorted(sensors, key=lambda sensor: order.get(sensor.variable, len(order)))  # stable: labels stay in order


def parts(station: Station) -> list[Part]:
    """Where each of a station's (or view's) sensors comes from."""
    out = []
    for sensor in station.sensors:
        source_station = sensor.station or station.id
        network = source_station.split("-", 1)[0]
        source = sensor.id.split("@", 1)[0]
        out.append(Part(sensor, source_station, network, source))
    return out


def hourly_axis(start: int, end: int) -> np.ndarray:
    """Every hour from `start` to `end` (Unix seconds), both rounded up to the hour."""
    first = math.ceil(start / HOUR) * HOUR
    last = math.floor(end / HOUR) * HOUR
    return np.arange(first, last + 1, HOUR, dtype=np.int64)


def days_between(start: int, end: int) -> list[date]:
    """The UTC days a span touches."""
    first = datetime.fromtimestamp(start, UTC).date()
    last = datetime.fromtimestamp(end, UTC).date()
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def build_series(
    station: Station,
    sensors: Sequence[Part],
    times: np.ndarray,
    day: Callable[[str, date], DayIndex | None],
    attribution: Mapping[str, str],
) -> Series:
    """A station's values on an hourly axis.

    Args:
        station: The station or view.
        sensors: Its sensors to include.
        times: The hourly axis.
        day: A network's day index, or None when there's no file for it.
        attribution: Network id -> its credit.
    """
    values = {part.sensor.id: np.full(len(times), np.nan, dtype=np.float32) for part in sensors}
    flags: dict[str, dict[str, str]] = {}
    if len(times):
        start = int(times[0])
        for when in days_between(int(times[0]), int(times[-1])):
            for part in sensors:
                index = day(part.network, when)
                found = index.get(part.station, part.source) if index is not None else None
                if found is None:
                    continue
                hours, numbers, day_flags = found
                at = (hours - start) // HOUR
                inside = (at >= 0) & (at < len(times))
                values[part.sensor.id][at[inside]] = numbers[inside]
                for position, flag in day_flags.items():
                    if inside[position]:
                        flags.setdefault(part.sensor.id, {})[str(int(at[position]))] = flag
    order = list(attribution)
    networks = sorted({part.network for part in sensors}, key=lambda n: order.index(n) if n in order else len(order))
    return Series(
        station=station.id,
        times=times.tolist(),
        series={sensor: _json_values(array) for sensor, array in values.items()},
        units={part.sensor.id: part.sensor.units for part in sensors},
        flags=flags,
        attribution=[attribution[n] for n in networks if n in attribution],
    )


def _json_values(values: np.ndarray) -> list[float | None]:
    # each float32 as the shortest decimal that reads back as it, so 541.02 isn't 541.0200195
    return [None if np.isnan(v) else float(np.format_float_positional(v, unique=True, trim="-")) for v in values]


def summarize(series: Series, kinds: Mapping[str, str], variables: Mapping[str, str]) -> dict[str, SensorSummary]:
    """Each sensor's summary over the series' span, leaving flagged values out.

    Args:
        series: The values.
        kinds: Variable id -> its kind (`instant`, `sum`, `mean`, `max`).
        variables: Sensor id -> its variable id.
    """
    out = {}
    for sensor, values in series.series.items():
        flagged = {int(i) for i in series.flags.get(sensor, {})}
        good = [(series.times[i], v) for i, v in enumerate(values) if v is not None and i not in flagged]
        summary = SensorSummary(count=len(good))
        if good:
            numbers = [v for _, v in good]
            summary.latest_time, summary.latest = good[-1]
            kind = kinds.get(variables.get(sensor, ""), "instant")
            if kind == "sum":
                summary.total = round(sum(numbers), 4)
            else:
                summary.max = max(numbers)
                if kind != "max":
                    summary.min = min(numbers)
                if kind == "instant":
                    summary.change = round(good[-1][1] - good[0][1], 4)
        out[sensor] = summary
    return out


def matches(station: Station, words: Iterable[str]) -> bool:
    """Whether every word is in the station's id, name, region or network."""
    text = " ".join(filter(None, (station.id, station.name, station.region, station.network, station.operator))).lower()
    return all(word in text for word in words)
