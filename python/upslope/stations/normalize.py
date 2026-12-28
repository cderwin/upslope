"""Upstream values -> observed variables: ids, units, the hourly axis, derived amounts and range flags.

Every network's values are stored the same way: one row per station, sensor and hour (Unix seconds at the top of
the hour, UTC), in the observed variable's units, with a flag when the value looks wrong. Only values that exist are
stored, so a later read that lacks a value never erases one.
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence

import numpy as np
import pyarrow as pa

from upslope.archive.conversions import convert_units
from upslope.config import Network, StationsConfig
from upslope.logging import get_logger
from upslope.stations.sources import UpstreamValue

logger = get_logger(__name__)

HOUR = 3600
# A value is put on the hour nearest it if it's this close; anything else is left out
SNAP_SECONDS = 10 * 60
# A gauge's running total dropping by more than this was reset (water year, servicing); smaller drops are jitter
RESET_MM = 25.0

# How observations are stored and passed around
SCHEMA = pa.schema(
    [
        ("station", pa.string()),
        ("sensor", pa.string()),
        ("time", pa.int64()),
        ("value", pa.float32()),
        ("flag", pa.string()),
    ]
)


def station_id(network_id: str, upstream_id: str) -> str:
    """A station's id: `<network>-<upstream id>`, with AWDB's triplet as `<id>-<state>` (`snotel-679-wa`)."""
    parts = upstream_id.split(":")
    if len(parts) == 3:  # AWDB: id:state:network
        parts = parts[:2]
    slug = "-".join(part.strip().lower() for part in parts)
    return f"{network_id}-{''.join(c if c.isalnum() or c in '-_.' else '-' for c in slug)}"


def empty() -> pa.Table:
    return SCHEMA.empty_table()


def normalize(network: Network, config: StationsConfig, values: Iterable[UpstreamValue]) -> pa.Table:
    """A network's upstream values as observed variables.

    Args:
        network: The network, whose `variables` say which upstream field gives which observed variable.
        config: The stations config, for the observed variables' units and valid ranges.
        values: Values as the upstream gave them.

    Returns:
        Rows in `SCHEMA`, sorted by station, sensor and time.
    """
    by_series: dict[tuple[str, str], list[UpstreamValue]] = defaultdict(list)
    for value in values:
        by_series[(value.upstream_id, value.field)].append(value)

    stations: list[str] = []
    sensors: list[str] = []
    times: list[np.ndarray] = []
    out: list[np.ndarray] = []
    flags: list[str | None] = []
    for upstream_id in sorted({key[0] for key in by_series}):
        sid = station_id(network.id, upstream_id)
        for variable_id, source in network.variables.items():
            series = by_series.get((upstream_id, source.field))
            if not series:
                continue
            variable = config.variable(variable_id)
            try:
                hours, hourly = _hourly(series, variable.units)
            except ValueError as e:
                logger.warning("%s %s: %s; left out", sid, source.field, e)
                continue
            if source.derive == "increments":
                hours, hourly = increments(hours, hourly)
            if not len(hours):
                continue
            stations.extend([sid] * len(hours))
            sensors.extend([variable_id] * len(hours))
            times.append(hours)
            out.append(hourly)
            flags.extend(_flags(hourly, variable.valid))
    if not times:
        return empty()
    return pa.table(
        {
            "station": pa.array(stations, pa.string()),
            "sensor": pa.array(sensors, pa.string()),
            "time": pa.array(np.concatenate(times), pa.int64()),
            "value": pa.array(np.concatenate(out).astype(np.float32), pa.float32()),
            "flag": pa.array(flags, pa.string()),
        },
        schema=SCHEMA,
    )


def _hourly(series: Sequence[UpstreamValue], units: str) -> tuple[np.ndarray, np.ndarray]:
    """One series on the hourly axis, in `units`: each value on its nearest hour (the last one, when two share it)."""
    by_units: dict[str, list[UpstreamValue]] = defaultdict(list)
    for value in series:
        by_units[value.units].append(value)
    hours: dict[int, float] = {}
    for upstream_units, group in by_units.items():
        converted = convert_units(np.array([v.value for v in group], dtype=np.float64), upstream_units, units)
        for value, number in sorted(zip(group, converted, strict=True), key=lambda pair: pair[0].time):
            hour = round(value.time / HOUR) * HOUR
            if abs(value.time - hour) <= SNAP_SECONDS and np.isfinite(number):
                hours[hour] = float(number)
    ordered = sorted(hours)
    return np.array(ordered, dtype=np.int64), np.array([hours[h] for h in ordered], dtype=np.float64)


def increments(hours: np.ndarray, totals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Hourly amounts from a gauge's running total.

    The amount in an hour is how far the total rose above the highest it had been, so the gauge's jitter (a 0.1 in
    dip and recovery) isn't counted as precipitation. A drop of more than `RESET_MM` is a reset: counting starts
    again from the new total. An hour is given only when the hour before it has a total too.

    Args:
        hours: Unix seconds, increasing, on the hour.
        totals: The running total at each, in mm.

    Returns:
        The hours with an amount, and the amounts.
    """
    out_hours: list[int] = []
    amounts: list[float] = []
    peak: float | None = None
    previous: int | None = None
    for hour, total in zip(hours.tolist(), totals.tolist(), strict=True):
        if peak is not None and total < peak - RESET_MM:
            peak = None
        if peak is not None and previous == hour - HOUR:
            out_hours.append(hour)
            amounts.append(max(0.0, total - peak))
        peak = total if peak is None else max(peak, total)
        previous = hour
    return np.array(out_hours, dtype=np.int64), np.array(amounts, dtype=np.float64)


def _flags(values: np.ndarray, valid: tuple[float, float] | None) -> list[str | None]:
    if valid is None:
        return [None] * len(values)
    low, high = valid
    return ["range" if not low <= value <= high else None for value in values.tolist()]
