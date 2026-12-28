"""Every forecast model, what's archived from it and what the map shows of it: `python/config/forecast.yaml`.

One config is the single source of truth for model names, variables and map layers:

- `variables` are what's archived: the standard variables every model's runs store in one form (names, units,
  accumulation conventions, encoding), which point forecasts read.
- `layers` are what the map shows. A gridded layer is drawn from archived variables (`from`), with a small set
  of derivations, colored with a named scale; image-only layers (UW WRF) are pictures UW draws.
- `models` say where each model's runs come from (`source`), which upstream field gives each variable it
  archives, and which layers its map shows.
- `stations` are weather station observations: the observed variables stored, the networks of stations they come
  from (and which upstream field gives each variable), and composite views of several stations' sensors.

The sync (`upslope.sync`) reads each complete run from its source once, archives it and draws its map frames.
Everything is validated at load time; whether an upstream really has a field is checked against the live data by
`upslope archive-check`.
"""

import hashlib
import json
import re
import string
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, Self

import yaml
from attrs import define, field
from cattrs import transform_error
from cattrs.preconf.pyyaml import make_converter
from cattrs.v import format_exception

# IDs appear in map URLs, storage keys and annotation image IDs, so keep them to a safe alphabet
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

# Template fields a UW WRF layer URL may use
URL_FIELDS = frozenset({"init", "hour"})

# How many recent runs to consider when looking for the newest one; covers a late or missing run
DEFAULT_LOOKBACK_HOURS = 48
# Runs every 6 hours, and two days of them kept, unless the config says otherwise
DEFAULT_START_TIMES = (0, 6, 12, 18)
DEFAULT_KEEP_RUNS = 8

# The format map frames are written in; part of every layer's fingerprint, so a new format redraws every layer
FRAME_FORMAT = "pmtiles-2"

# The int16 codes a value may take; -32768 is left for no data
INT16_CODES = 65535


class ConfigError(ValueError):
    """The config is invalid."""


def check_id(kind: str, value: str) -> None:
    if not ID_PATTERN.match(value) or ".." in value:
        raise ConfigError(f"{kind} id {value!r} must be lowercase letters, digits, '.', '_' or '-'")


def _digest(payload: object) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


@define(frozen=True)
class HourRange:
    """Forecast hours: `first` to `last` inclusive, every `step` hours.

    Attributes:
        last: Last forecast hour.
        first: First forecast hour.
        step: Hours between them.
    """

    last: int
    first: int = 0
    step: int = 3

    def __attrs_post_init__(self) -> None:
        if self.first < 0 or self.step < 1 or self.last < self.first:
            raise ConfigError(f"invalid hours {self.first}..{self.last} every {self.step}")

    @property
    def hours(self) -> list[int]:
        """Every forecast hour in the range, in order."""
        return list(range(self.first, self.last + 1, self.step))


@define(frozen=True)
class ValueQuantization:
    """How numbers are stored: as int16 steps. A value `v` is stored as `round((v - offset) / step)`, with values
    outside `min`..`max` clamped to them.

    Attributes:
        step: Value of one step, in the units of what's stored.
        min: Smallest value stored exactly.
        max: Largest value stored exactly.
    """

    step: float
    min: float
    max: float

    def __attrs_post_init__(self) -> None:
        if self.step <= 0 or self.min >= self.max:
            raise ConfigError(f"values need a positive step and min < max, not {self.step} over {self.min}..{self.max}")
        if (self.max - self.min) / self.step > INT16_CODES - 1:
            raise ConfigError(
                f"values from {self.min} to {self.max} in steps of {self.step} take more than {INT16_CODES} int16 codes"
            )

    @property
    def offset(self) -> float:
        """The value of code 0: the range's middle, rounded to a whole step so stored values stay whole steps."""
        return round((self.min + self.max) / 2 / self.step) * self.step

    def fingerprint_payload(self) -> list[float]:
        return [self.step, self.min, self.max]


# --- variables: what's archived

# How a standard variable relates to time: a value at the lead time, or an amount or mean over the interval that
# ends at it (since the variable's previous lead time with data, or the start of the run)
VariableKind = Literal["instant", "sum", "mean"]


@define(frozen=True)
class Variable:
    """A standard variable: what every model's runs store under its id.

    Attributes:
        id: Variable name in the stores, e.g. `temperature_2m`.
        name: Display name (point forecasts), also stored as the array's `long_name`.
        units: Units values are stored in (see `upslope.archive.conversions.UNITS`).
        values: How values are stored: int16 steps, in `units`.
        kind: `instant`, or a `sum` or `mean` over the interval ending at each lead time.
    """

    id: str
    name: str
    units: str
    values: ValueQuantization
    kind: VariableKind = "instant"

    def __attrs_post_init__(self) -> None:
        from upslope.archive.conversions import UNITS

        check_id("variable", self.id)
        if self.units not in UNITS:
            raise ConfigError(f"variable {self.id}: unknown units {self.units!r}; known: {', '.join(sorted(UNITS))}")


# --- layers: what the map shows

# How a gridded layer's field is computed from a run's archived variables
LayerDerivation = Literal["value", "wind_speed", "sum", "accumulated"]


@define(frozen=True)
class Layer:
    """Something the map shows, whichever model it comes from: one of the map's variable choices.

    A gridded layer is drawn from archived variables (`variables`, `from` in the config file); an image-only layer
    (no `from`) is shown only by models whose source draws its own images (UW WRF).

    Attributes:
        id: Stable identifier, used in map URLs and storage keys.
        name: Display name.
        group: Heading it's listed under on the map, e.g. `Snow`.
        variables: The archived variables it's drawn from: one, or a wind's u and v for `wind_speed`.
        derive: How its field is computed at a forecast hour:
            `value`: the variable at that hour.
            `wind_speed`: speed from the u and v components.
            `sum`: a `sum` variable's amounts over the last `hours` hours (e.g. 3-hour precipitation).
            `accumulated`: a `sum` variable's amounts since the run started.
        hours: The interval of a `sum`.
        scale: Color scale (a key of `upslope.sync.scales.SCALES`), which also sets the display units.
        values: How its numbers are stored for the map's value readout, in the scale's display units.
        short: Short label beside its group's button on the map, e.g. `Depth` (defaults to `name`).
    """

    id: str
    name: str
    group: str | None = None
    variables: tuple[str, ...] = ()
    derive: LayerDerivation = "value"
    hours: int | None = None
    scale: str | None = None
    values: ValueQuantization | None = None
    short: str | None = None

    def __attrs_post_init__(self) -> None:
        from upslope.sync.scales import SCALES

        check_id("layer", self.id)
        if not self.variables:
            if self.scale is not None or self.values is not None or self.hours is not None or self.derive != "value":
                raise ConfigError(f"layer {self.id}: only layers drawn `from` variables take derive, hours, scale or values")
            return
        count = 2 if self.derive == "wind_speed" else 1
        if len(self.variables) != count:
            raise ConfigError(f"layer {self.id}: {self.derive!r} takes {count} variable(s), not {list(self.variables)}")
        if (self.derive == "sum") != (self.hours is not None) or (self.hours is not None and self.hours < 1):
            raise ConfigError(f"layer {self.id}: {self.derive!r} {'needs' if self.derive == 'sum' else 'takes no'} positive `hours`")
        if self.scale not in SCALES:
            raise ConfigError(f"layer {self.id}: unknown scale {self.scale!r}; known: {', '.join(sorted(SCALES))}")
        if self.values is None:
            raise ConfigError(f"layer {self.id}: needs `values` for the map's value readout")

    @property
    def gridded(self) -> bool:
        """Drawn from archived variables (rather than an image-only layer)."""
        return bool(self.variables)

    def fingerprint_payload(self) -> dict:
        from upslope.sync.scales import SCALES

        return {
            "variables": list(self.variables),
            "derive": self.derive,
            "hours": self.hours,
            "scale": SCALES[self.scale].fingerprint_payload() if self.scale else None,
            "values": self.values.fingerprint_payload() if self.values else None,
        }


# --- models


@define(frozen=True)
class ChunkShape:
    """An archived array's inner chunk (what one read decodes): lead times by grid rows by grid columns.

    A model's `chunks` may give only some sizes; the rest come from `defaults`.
    """

    leads: int | None = None
    rows: int | None = None
    cols: int | None = None

    def merged(self, defaults: "ChunkShape") -> "ChunkShape":
        """These sizes, with those left out taken from `defaults`."""
        return ChunkShape(self.leads or defaults.leads, self.rows or defaults.rows, self.cols or defaults.cols)


@define(frozen=True)
class ShardShape:
    """How many grid cells one shard (one stored object) covers; a shard always holds every lead time.

    Each size must be a whole number of chunks. A model's `shards` may give only some sizes.
    """

    rows: int | None = None
    cols: int | None = None

    def merged(self, defaults: "ShardShape") -> "ShardShape":
        """These sizes, with those left out taken from `defaults`."""
        return ShardShape(self.rows or defaults.rows, self.cols or defaults.cols)


@define(frozen=True)
class Defaults:
    """Settings each model takes unless it sets its own.

    Attributes:
        region: (west, south, east, north) in degrees: the area gridded models keep and draw.
        start_times: UTC hours of the runs to sync.
        keep_runs: How many of a model's newest runs to keep, archived and on the map.
        runs_per_check: Most runs of a model archived per check: a new run, plus a little of any backlog.
        lookback_hours: How far back to look for runs.
        chunks: Inner chunk shape of archived arrays.
        shards: Shard size of archived arrays, in grid cells.
    """

    region: tuple[float, float, float, float]
    start_times: list[int] = field(factory=lambda: list(DEFAULT_START_TIMES))
    keep_runs: int = DEFAULT_KEEP_RUNS
    runs_per_check: int = 2
    lookback_hours: int = DEFAULT_LOOKBACK_HOURS
    chunks: ChunkShape = ChunkShape(6, 64, 64)
    shards: ShardShape = ShardShape(512, 512)


@define(frozen=True)
class DynamicalSourceConfig:
    """Runs read from a dynamical.org dataset (https://dynamical.org/catalog/).

    Attributes:
        dataset: Catalog dataset id, e.g. `noaa-hrrr-forecast-48-hour-virtual`.
        kind: Source kind, `dynamical`.
    """

    dataset: str
    kind: Literal["dynamical"] = "dynamical"

    def describe(self) -> str:
        return f"dynamical.org {self.dataset}"


@define(frozen=True)
class OpenMeteoSourceConfig:
    """Runs read from Open-Meteo's open data (`s3://openmeteo/data_run/<domain>/`).

    Attributes:
        domain: Open-Meteo domain, e.g. `ecmwf_ifs025`.
        kind: Source kind, `openmeteo`.
    """

    domain: str
    kind: Literal["openmeteo"] = "openmeteo"

    def describe(self) -> str:
        return f"Open-Meteo {self.domain}"


@define(frozen=True)
class UwWrfSourceConfig:
    """Map images published by UW WRF, placed on the map with the georegistration annotations. Nothing is archived.

    Attributes:
        kind: Source kind, `uw_wrf`.
    """

    kind: Literal["uw_wrf"] = "uw_wrf"

    def describe(self) -> str:
        return "UW WRF images"


GriddedSourceConfig = DynamicalSourceConfig | OpenMeteoSourceConfig
SourceConfig = DynamicalSourceConfig | OpenMeteoSourceConfig | UwWrfSourceConfig


@define(frozen=True)
class TerrainConfig:
    """Where a model's terrain (surface height above sea level) comes from; give exactly one.

    Prefer the model's own `field` where its source publishes one; otherwise Open-Meteo's static surface height for
    the same model (`openmeteo`), used only where its grid lines up with the run's.

    Attributes:
        field: An upstream field of the run, e.g. `geopotential_height_surface` (its first lead time with data).
        openmeteo: An Open-Meteo domain whose `data/<domain>/static/HSURF.om` gives it, e.g. `cmc_gem_hrdps`.
    """

    field: str | None = None
    openmeteo: str | None = None

    def __attrs_post_init__(self) -> None:
        if (self.field is None) == (self.openmeteo is None):
            raise ConfigError("terrain takes one of field or openmeteo")

    def describe(self) -> str:
        """Where the terrain came from, for the stored array's `source` attribute."""
        return self.field if self.field is not None else f"Open-Meteo {self.openmeteo} static HSURF"


# How a standard variable is computed from upstream fields (see SourceField)
Derivation = Literal[
    "value", "run_total", "run_total_mean", "rate", "reset_6h_mean", "grid_wind_u", "grid_wind_v",
    "speed_direction_u", "speed_direction_v", "freezing_level",
]
# Upstream fields each derivation takes: (fewest, most)
_DERIVATION_FIELDS: dict[str, tuple[int, int]] = {
    "grid_wind_u": (2, 2), "grid_wind_v": (2, 2), "speed_direction_u": (2, 2), "speed_direction_v": (2, 2),
    "freezing_level": (1, 2),
}
# The kind of standard variable a derivation gives, where it gives only one (a mean over each interval may also
# stand in for an instant value, e.g. GFS's cloud cover)
_DERIVATION_KINDS: dict[str, tuple[str, ...]] = {"run_total": ("sum",), "rate": ("sum",)}


@define(frozen=True)
class SourceField:
    """Which upstream fields give a standard variable, and how. In the config, a bare name is `{fields: [<name>]}`.

    Attributes:
        fields: Upstream variable names: one, or two for winds (u and v, or speed and direction) and optionally a
            freezing level's surface height.
        derive: How to compute the standard variable (see `upslope.archive.conversions.derive`):
            `value`: the field as it is (an instant value, or already an amount or mean over each interval).
            `run_total`: an amount accumulated since the run started, as the amount over each interval.
            `run_total_mean`: an integral since the run started (e.g. W s m-2), as the mean over each interval.
            `rate`: a rate averaged over each interval (e.g. kg m-2 s-1), as the amount over the interval.
            `reset_6h_mean`: a mean since the last lead time divisible by 6 (GFS), as the mean over each interval.
            `grid_wind_u`, `grid_wind_v`: the eastward or northward wind from grid-relative u and v.
            `speed_direction_u`, `speed_direction_v`: the eastward or northward wind from a speed and the direction
                it blows from (degrees clockwise from true north).
            `freezing_level`: a freezing-level height, with missing, zero or negative heights, or (given a second
                field, the surface height) heights at or below the surface, as 0.
    """

    fields: tuple[str, ...]
    derive: Derivation = "value"

    def __attrs_post_init__(self) -> None:
        fewest, most = _DERIVATION_FIELDS.get(self.derive, (1, 1))
        if not fewest <= len(self.fields) <= most:
            count = str(fewest) if fewest == most else f"{fewest}-{most}"
            raise ConfigError(f"{self.derive!r} takes {count} field(s), not {list(self.fields)}")

    def describe(self) -> str:
        """How the value was made, for the stored array's `source` attribute."""
        fields = ", ".join(self.fields)
        return fields if self.derive == "value" else f"{self.derive}({fields})"


@define(frozen=True)
class MapLayerConfig:
    """One of a model's map layers. In the config, a gridded model's layer may be just its id.

    Attributes:
        id: The layer (one of `layers`).
        hours: Forecast hours to draw, if not the model's.
        url: UW WRF only: image URL template with `{init:<strftime format>}` and `{hour:<format>}` fields.
        maptype: UW WRF only: the georegistration annotations' maptype to place its images with.
    """

    id: str
    hours: HourRange | None = None
    url: str | None = None
    maptype: str | None = None

    def image_url(self, initialized: datetime, hour: int) -> str:
        """The URL of one UW WRF image."""
        if self.url is None:
            raise ValueError(f"layer {self.id} has no image URL")
        return self.url.format(init=initialized.astimezone(UTC), hour=hour)


@define(frozen=True)
class MapConfig:
    """What the map shows of a model.

    Attributes:
        layers: Its layers, in the order the map lists them.
        hours: Forecast hours to draw (gridded models), if not every lead time a layer can be drawn at.
    """

    layers: list[MapLayerConfig]
    hours: HourRange | None = None


@define(frozen=True)
class Model:
    """A forecast model: where its runs come from, what's archived from them, and what the map shows.

    Attributes:
        id: Stable identifier, used in map URLs and storage keys.
        name: Display name, on the map and in point forecasts.
        source: Where its runs come from.
        start_times: UTC hours of the runs to sync.
        keep_runs: How many of its newest runs to keep, archived and on the map.
        lookback_hours: How far back to look for runs.
        attribution: Credit for the data, stored with each run and shown with its frames.
        region: Gridded models: (west, south, east, north) in degrees, the area kept and drawn.
        leads: Gridded models: lead times every run is archived with. Runs share this axis, so they line up; times
            a run lacks are left empty.
        variables: Gridded models: standard variable id -> the upstream fields that give it.
        terrain: Gridded models: where the terrain comes from, archived with each run; None if it has none.
        chunks: Chunk sizes, over `defaults.chunks`.
        shards: Shard sizes, over `defaults.shards`.
        map: What the map shows of it; None for a model only point forecasts show.
    """

    id: str
    name: str
    source: SourceConfig
    start_times: list[int]
    keep_runs: int
    lookback_hours: int = DEFAULT_LOOKBACK_HOURS
    attribution: str | None = None
    region: tuple[float, float, float, float] | None = None
    leads: list[HourRange] = field(factory=list)
    variables: dict[str, SourceField] = field(factory=dict)
    terrain: TerrainConfig | None = None
    chunks: ChunkShape = ChunkShape()
    shards: ShardShape = ShardShape()
    map: MapConfig | None = None

    def __attrs_post_init__(self) -> None:
        check_id("model", self.id)
        if not self.start_times or any(not 0 <= hour < 24 for hour in self.start_times):
            raise ConfigError(f"model {self.id}: start_times must be UTC hours from 0 to 23")
        if self.keep_runs < 1:
            raise ConfigError(f"model {self.id}: keep_runs must be at least 1")
        if not self.gridded:
            if self.region is not None or self.leads or self.variables or self.terrain is not None:
                raise ConfigError(f"model {self.id}: a {self.source.kind} model archives nothing (no region, leads, variables or terrain)")
            if self.map is None:
                raise ConfigError(f"model {self.id}: a {self.source.kind} model needs a map")
            return
        if self.region is None:
            raise ConfigError(f"model {self.id}: a gridded model needs a region")
        west, south, east, north = self.region
        if not (-180 <= west < east <= 180 and -85 <= south < north <= 85):
            raise ConfigError(f"model {self.id}: region must be (west, south, east, north) in degrees")
        hours = self.lead_hours
        if not hours or hours != sorted(set(hours)):
            raise ConfigError(f"model {self.id}: leads must be increasing and not overlap")
        if not self.variables:
            raise ConfigError(f"model {self.id} has no variables")

    @property
    def gridded(self) -> bool:
        """Its runs are gridded data (archived, and drawn into map frames), not images."""
        return not isinstance(self.source, UwWrfSourceConfig)

    @property
    def lead_hours(self) -> list[int]:
        """Every lead time, in order."""
        return [hour for hours in self.leads for hour in hours.hours]

    def initializations(self, now: datetime) -> list[datetime]:
        """Run initialization times within the lookback window, newest first.

        Args:
            now: Current time (timezone-aware). Only runs at or before it are returned.

        Returns:
            Initialization times in UTC.
        """
        now = now.astimezone(UTC)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        earliest = now - timedelta(hours=self.lookback_hours)
        times = []
        while day + timedelta(hours=24) > earliest:
            times.extend(day + timedelta(hours=hour) for hour in self.start_times)
            day -= timedelta(days=1)
        return sorted((t for t in times if earliest < t <= now), reverse=True)


@define(frozen=True)
class MapLayer:
    """One layer of one model's map, resolved from the config: what to draw, at which hours, and how.

    Attributes:
        id: Layer id.
        name: Display name.
        layer: The layer's definition.
        hours: Forecast hours to draw.
        fingerprint: Identifies the frames it produces (see `ForecastConfig.layer_fingerprint`).
        url: UW WRF image URL template.
        maptype: UW WRF annotations' maptype.
    """

    id: str
    name: str
    layer: Layer
    hours: list[int]
    fingerprint: str
    url: str | None = None
    maptype: str | None = None

    def image_url(self, initialized: datetime, hour: int) -> str:
        """The URL of one UW WRF image."""
        if self.url is None:
            raise ValueError(f"layer {self.id} has no image URL")
        return self.url.format(init=initialized.astimezone(UTC), hour=hour)


# --- stations: weather station observations (`upslope.stations`)

# `instant`, or a `sum`, `mean` or `max` over the hour ending at each observation
ObservationKind = Literal["instant", "sum", "mean", "max"]
# How an upstream field gives an observed variable: as it is, or the hourly amounts from a gauge's running total
ObservationDerivation = Literal["value", "increments"]


@define(frozen=True)
class ObservedVariable:
    """A standard observed variable: what every network's stations are stored and served as.

    Attributes:
        id: Variable id, e.g. `air_temperature`; also a sensor's id (`air_temperature@summit` in a view).
        name: Display name.
        units: Units values are stored and served in (see `upslope.archive.conversions.UNITS`).
        kind: `instant`, or a `sum`, `mean` or `max` over the hour ending at each observation.
        forecast: The forecast variable it compares with (one of `variables`), if any.
        valid: (min, max) in `units`: values outside it are kept but flagged `range`.
    """

    id: str
    name: str
    units: str
    kind: ObservationKind = "instant"
    forecast: str | None = None
    valid: tuple[float, float] | None = None

    def __attrs_post_init__(self) -> None:
        from upslope.archive.conversions import UNITS

        check_id("observed variable", self.id)
        if self.units not in UNITS:
            raise ConfigError(f"observed variable {self.id}: unknown units {self.units!r}; known: {', '.join(sorted(UNITS))}")
        if self.valid is not None and self.valid[0] >= self.valid[1]:
            raise ConfigError(f"observed variable {self.id}: valid must be [min, max] with min < max")


@define(frozen=True)
class ObservedField:
    """Which upstream field gives an observed variable. In the config, a bare name is `{field: <name>}`.

    Attributes:
        field: The upstream's name for it, e.g. `air_temp` (snowobs) or `TOBS` (AWDB).
        derive: `value` as it is, or `increments`: hourly amounts from a gauge's running total (resets and
            jitter handled in `upslope.stations.normalize`).
    """

    field: str
    derive: ObservationDerivation = "value"


@define(frozen=True)
class SnowobsSourceConfig:
    """Stations from the snowobs weather API (api.snowobs.com, NWAC's station data). Needs `SNOWOBS_TOKEN`.

    Attributes:
        source: snowobs' name for the network, e.g. `nwac`.
        kind: Source kind, `snowobs`.
    """

    source: str
    kind: Literal["snowobs"] = "snowobs"


@define(frozen=True)
class AwdbSourceConfig:
    """Stations from the NRCS Air and Water Database REST API (SNOTEL and other NRCS networks), all states.

    Attributes:
        network: AWDB network code, e.g. `SNTL`.
        kind: Source kind, `awdb`.
    """

    network: str
    kind: Literal["awdb"] = "awdb"


StationSourceConfig = SnowobsSourceConfig | AwdbSourceConfig


@define(frozen=True)
class Network:
    """A network of weather stations, read from one source.

    Attributes:
        id: Stable identifier, the prefix of its stations' ids (`nwac-28`) and in storage keys.
        name: Display name.
        source: Where its observations come from.
        variables: Observed variable id -> the upstream field that gives it; other fields are ignored.
        attribution: Credit for the data, served with every response that has it.
        url: Where to read about the network.
        lookback_hours: How far back each check reads, so late or revised observations are picked up.
    """

    id: str
    name: str
    source: StationSourceConfig
    variables: dict[str, ObservedField]
    attribution: str
    url: str | None = None
    lookback_hours: int = 6

    def __attrs_post_init__(self) -> None:
        check_id("network", self.id)
        if not 1 <= self.lookback_hours <= 24 * 31:
            raise ConfigError(f"network {self.id}: lookback_hours must be 1 to {24 * 31}")


@define(frozen=True)
class ViewSensor:
    """Sensors one station gives a view.

    Attributes:
        station: The station's id, e.g. `nwac-29`.
        label: What the view calls its sensors, e.g. `Summit`; lowercased, it suffixes their ids (`wind_speed@summit`).
        variables: The observed variables to take from it; None for all it has.
    """

    station: str
    label: str
    variables: list[str] | None = None

    @property
    def key(self) -> str:
        return re.sub(r"[^a-z0-9]+", "-", self.label.lower()).strip("-")


@define(frozen=True)
class View:
    """A composite station: chosen sensors of several stations, e.g. a sheltered site's snow and a ridge's wind.

    Attributes:
        id: Stable identifier, used like a station's.
        name: Display name.
        sensors: Where its sensors come from, in display order.
    """

    id: str
    name: str
    sensors: list[ViewSensor]

    def __attrs_post_init__(self) -> None:
        check_id("view", self.id)
        if not self.sensors:
            raise ConfigError(f"view {self.id}: needs at least one station's sensors")
        keys = [sensor.key for sensor in self.sensors]
        if "" in keys or len(set(keys)) != len(keys):
            raise ConfigError(f"view {self.id}: sensor labels must be distinct and not empty")


@define(frozen=True)
class StationsConfig:
    """Weather station observations: the variables stored, the networks they come from and composite views.

    Attributes:
        variables: The observed variables, in display order.
        networks: The networks, in display order.
        views: Composite stations, in display order.
    """

    variables: list[ObservedVariable]
    networks: list[Network]
    views: list[View] = field(factory=list)

    def __attrs_post_init__(self) -> None:
        variable_ids = [v.id for v in self.variables]
        for kind, ids in (
            ("observed variable", variable_ids),
            ("network", [n.id for n in self.networks]),
            ("view", [v.id for v in self.views]),
        ):
            if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
                raise ConfigError(f"duplicate {kind} ids {duplicates}")
        for network in self.networks:
            if unknown := sorted(set(network.variables) - set(variable_ids)):
                raise ConfigError(f"network {network.id}: {', '.join(unknown)} aren't observed variables")
            for variable_id, source in network.variables.items():
                if source.derive == "increments" and self.variable(variable_id).kind != "sum":
                    raise ConfigError(f"network {network.id}: increments give a sum, but {variable_id} isn't one")
        network_ids = {n.id for n in self.networks}
        for view in self.views:
            for sensor in view.sensors:
                if sensor.station.split("-", 1)[0] not in network_ids:
                    raise ConfigError(f"view {view.id}: {sensor.station} isn't in one of the networks")
                if unknown := sorted(set(sensor.variables or ()) - set(variable_ids)):
                    raise ConfigError(f"view {view.id}: {', '.join(unknown)} aren't observed variables")

    def variable(self, variable_id: str) -> ObservedVariable:
        """An observed variable by id. Raises KeyError if there's none."""
        for variable in self.variables:
            if variable.id == variable_id:
                return variable
        raise KeyError(variable_id)

    def network(self, network_id: str) -> Network | None:
        return next((n for n in self.networks if n.id == network_id), None)

    def view(self, view_id: str) -> View | None:
        return next((v for v in self.views if v.id == view_id), None)


@define(frozen=True)
class ForecastConfig:
    """Every model, the variables archived from them and the layers the map shows.

    Attributes:
        defaults: Settings models take unless they set their own.
        variables: The standard variables, in display order.
        layers: The map's layers, in display order.
        models: The models, in display order.
        default_model: The model the map opens on, and switches to when the viewer's model lacks a layer.
        stations: Weather station observations; None without any.
    """

    defaults: Defaults
    variables: list[Variable]
    layers: list[Layer]
    models: list[Model]
    default_model: str | None = None
    stations: StationsConfig | None = None
    _map_layers: dict[str, list[MapLayer]] = field(factory=dict, init=False, eq=False, repr=False)

    def __attrs_post_init__(self) -> None:
        for kind, ids in (
            ("variable", [v.id for v in self.variables]),
            ("layer", [layer.id for layer in self.layers]),
            ("model", [m.id for m in self.models]),
        ):
            if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
                raise ConfigError(f"duplicate {kind} ids {duplicates}")
        if self.defaults.runs_per_check < 1:
            raise ConfigError("defaults: runs_per_check must be at least 1")
        variables = {variable.id: variable for variable in self.variables}
        for layer in self.layers:
            self._check_layer(layer, variables)
        for model in self.models:
            for variable_id, source in model.variables.items():
                variable = variables.get(variable_id)
                if variable is None:
                    raise ConfigError(f"model {model.id}: {variable_id} isn't one of the variables")
                kinds = _DERIVATION_KINDS.get(source.derive)
                if kinds is not None and variable.kind not in kinds:
                    raise ConfigError(f"model {model.id}: {source.derive!r} gives a {kinds[0]}, but {variable_id} is {variable.kind}")
            if model.gridded:
                self.chunking(model)  # validates the sizes
            self._map_layers[model.id] = self._resolve_map(model)
        if self.default_model is not None:
            default = self.model(self.default_model)
            if default is None or default.map is None:
                raise ConfigError(f"default_model {self.default_model!r} isn't a model on the map")
        if self.stations is not None:
            for observed in self.stations.variables:
                if observed.forecast is not None and observed.forecast not in variables:
                    raise ConfigError(f"observed variable {observed.id}: forecast {observed.forecast!r} isn't one of the variables")

    @staticmethod
    def _check_layer(layer: Layer, variables: dict[str, Variable]) -> None:
        from upslope.sync.scales import SCALES, conversion

        for variable_id in layer.variables:
            variable = variables.get(variable_id)
            if variable is None:
                raise ConfigError(f"layer {layer.id}: {variable_id} isn't one of the variables")
            if layer.derive in ("sum", "accumulated") and variable.kind != "sum":
                raise ConfigError(f"layer {layer.id}: {layer.derive!r} needs a sum variable, but {variable_id} is {variable.kind}")
            if layer.scale is not None and conversion(variable.units, SCALES[layer.scale].units) is None:
                raise ConfigError(f"layer {layer.id}: can't show {variable_id} ({variable.units}) in {SCALES[layer.scale].units}")

    def _resolve_map(self, model: Model) -> list[MapLayer]:
        if model.map is None:
            return []
        ids = [ref.id for ref in model.map.layers]
        if not ids:
            raise ConfigError(f"model {model.id}: its map has no layers")
        if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
            raise ConfigError(f"model {model.id}: duplicate map layers {duplicates}")
        return [self._resolve_layer(model, ref) for ref in model.map.layers]

    def _resolve_layer(self, model: Model, ref: MapLayerConfig) -> MapLayer:
        layer = self.layer(ref.id)
        if layer is None:
            raise ConfigError(f"model {model.id}: map layer {ref.id} isn't one of the layers")
        where = f"model {model.id}: map layer {ref.id}"
        if not model.gridded:
            if ref.url is None or ref.maptype is None or ref.hours is None:
                raise ConfigError(f"{where} needs a url, hours and maptype")
            check_id("maptype", ref.maptype)
            _check_url(where, ref)
            hours = ref.hours.hours
            payload = {"format": FRAME_FORMAT, "url": ref.url, "hours": hours, "maptype": ref.maptype}
            return MapLayer(layer.id, layer.name, layer, hours, _digest(payload), ref.url, ref.maptype)
        if ref.url is not None or ref.maptype is not None:
            raise ConfigError(f"{where}: only UW WRF layers take a url or maptype")
        if not layer.gridded:
            raise ConfigError(f"{where} is an image-only layer, which a gridded model can't draw")
        if missing := [v for v in layer.variables if v not in model.variables]:
            raise ConfigError(f"{where} is drawn from {', '.join(missing)}, which the model doesn't archive")
        drawable = _drawable_hours(layer, model.lead_hours)
        if ref.hours is not None:
            # a layer's own hours must all be drawable
            if bad := [hour for hour in ref.hours.hours if hour not in drawable]:
                raise ConfigError(f"{where} can't be drawn at hours {bad} from the model's lead times")
            hours = ref.hours.hours
        elif model.map is not None and model.map.hours is not None:
            # the model's hours, at those each layer can be drawn at (a 3-hour sum starts at hour 3)
            hours = [hour for hour in model.map.hours.hours if hour in drawable]
        else:
            hours = drawable
        if not hours:
            raise ConfigError(f"{where} can't be drawn at any of the model's lead times")
        payload = {
            "format": FRAME_FORMAT,
            "archive": self.archive_fingerprint(model),
            "layer": layer.fingerprint_payload(),
            "hours": hours,
        }
        return MapLayer(layer.id, layer.name, layer, hours, _digest(payload))

    def variable(self, variable_id: str) -> Variable:
        """Look up a standard variable by id. Raises KeyError if there's none."""
        for variable in self.variables:
            if variable.id == variable_id:
                return variable
        raise KeyError(variable_id)

    def layer(self, layer_id: str) -> Layer | None:
        """Look up a layer by id."""
        return next((layer for layer in self.layers if layer.id == layer_id), None)

    def model(self, model_id: str) -> Model | None:
        """Look up a model by id."""
        return next((model for model in self.models if model.id == model_id), None)

    @property
    def gridded_models(self) -> list[Model]:
        """The models whose runs are archived (point forecasts show them)."""
        return [model for model in self.models if model.gridded]

    @property
    def map_models(self) -> list[Model]:
        """The models the map shows."""
        return [model for model in self.models if model.map is not None]

    @property
    def domain(self) -> tuple[float, float, float, float] | None:
        """(west, south, east, north) of the area every gridded model's region fits in: where point forecasts are
        answered. None without gridded models."""
        regions = [model.region for model in self.gridded_models if model.region is not None]
        if not regions:
            return None
        return (min(r[0] for r in regions), min(r[1] for r in regions), max(r[2] for r in regions), max(r[3] for r in regions))

    def map_layers(self, model: Model) -> list[MapLayer]:
        """A model's map layers, resolved, in the order the map lists them; empty for a model not on the map."""
        return self._map_layers.get(model.id, [])

    @property
    def maptypes(self) -> set[str]:
        """Every maptype a UW WRF layer uses (the others need no annotations)."""
        return {layer.maptype for model in self.models for layer in self.map_layers(model) if layer.maptype is not None}

    def chunking(self, model: Model) -> tuple[ChunkShape, ShardShape]:
        """A model's chunk and shard sizes, with defaults filled in. Raises ConfigError if they don't fit together."""
        chunks = model.chunks.merged(self.defaults.chunks)
        shards = model.shards.merged(self.defaults.shards)
        if min(chunks.leads or 0, chunks.rows or 0, chunks.cols or 0, shards.rows or 0, shards.cols or 0) < 1:
            raise ConfigError(f"model {model.id}: chunk and shard sizes must be positive")
        if (shards.rows or 0) % (chunks.rows or 1) or (shards.cols or 0) % (chunks.cols or 1):
            raise ConfigError(f"model {model.id}: shards ({shards.rows} x {shards.cols}) must be whole chunks ({chunks.rows} x {chunks.cols})")
        return chunks, shards

    def archive_fingerprint(self, model: Model) -> str:
        """Identify what a run of a gridded model is archived as: its source, grid, leads, chunking, variables and
        terrain. A run archived under another digest is archived again (see `upslope.sync.driver`)."""
        chunks, shards = self.chunking(model)
        payload = {
            "source": [model.source.kind, getattr(model.source, "dataset", None) or getattr(model.source, "domain", None)],
            "region": list(model.region or ()),
            "leads": model.lead_hours,
            "chunks": [chunks.leads, chunks.rows, chunks.cols, shards.rows, shards.cols],
            "variables": {
                variable_id: [list(source.fields), source.derive, self.variable(variable_id).units,
                              self.variable(variable_id).kind, self.variable(variable_id).values.fingerprint_payload()]
                for variable_id, source in sorted(model.variables.items())
            },
            "terrain": [model.terrain.field, model.terrain.openmeteo] if model.terrain else None,
        }
        return _digest(payload)

    @classmethod
    def load(cls, path: Path) -> Self:
        """Load and validate the config from a YAML file.

        Args:
            path: Path to the YAML file.

        Returns:
            The config. Raises ConfigError (or a cattrs error naming the bad field) if it is invalid.
        """
        data = yaml.safe_load(path.read_text())
        if not isinstance(data, dict):
            raise ConfigError(f"invalid {path.name}: the config must be a mapping")
        return cls.from_dict(data, path.name)

    @classmethod
    def from_dict(cls, data: dict, name: str = "config") -> Self:
        """Build and validate the config from its parsed YAML (see `load`)."""
        converter = make_converter(forbid_extra_keys=True)
        structure_field = converter.get_structure_hook(SourceField)
        converter.register_structure_hook(
            SourceField, lambda value, type_: SourceField((value,)) if isinstance(value, str) else structure_field(value, type_)
        )
        structure_observed = converter.get_structure_hook(ObservedField)
        converter.register_structure_hook(
            ObservedField, lambda value, type_: ObservedField(value) if isinstance(value, str) else structure_observed(value, type_)
        )
        structure_ref = converter.get_structure_hook(MapLayerConfig)
        converter.register_structure_hook(
            MapLayerConfig, lambda value, type_: MapLayerConfig(value) if isinstance(value, str) else structure_ref(value, type_)
        )
        try:
            return converter.structure(_normalize(data), cls)
        except BaseExceptionGroup as e:
            raise ConfigError(f"invalid {name}: " + "; ".join(transform_error(e, format_exception=_format_error))) from e


def region(model: Model) -> tuple[float, float, float, float]:
    """A gridded model's region. Raises ValueError for a model without one (UW WRF)."""
    if model.region is None:
        raise ValueError(f"model {model.id} has no region")
    return model.region


def _drawable_hours(layer: Layer, leads: list[int]) -> list[int]:
    """The lead times a gridded layer can be drawn at: every one, but a `sum` needs a lead time (or the run's start)
    exactly `hours` earlier, so its amounts cover the whole interval."""
    if layer.derive != "sum" or layer.hours is None:
        return list(leads)
    starts = {0, *leads}
    return [hour for hour in leads if hour >= layer.hours and hour - layer.hours in starts]


def _check_url(where: str, ref: MapLayerConfig) -> None:
    assert ref.url is not None and ref.hours is not None
    try:
        fields = {name for _, name, _, _ in string.Formatter().parse(ref.url) if name is not None}
    except ValueError as e:
        raise ConfigError(f"{where}: malformed url template: {e}") from e
    if fields != URL_FIELDS:
        raise ConfigError(f"{where}: url must use exactly the fields {sorted(URL_FIELDS)}, not {sorted(fields)}")
    try:
        ref.image_url(datetime(2026, 1, 1, tzinfo=UTC), ref.hours.first)
    except (ValueError, TypeError) as e:
        raise ConfigError(f"{where}: url template does not format: {e}") from e


def _normalize(data: dict) -> dict:
    """The config file's shorthand, spelled out: `variables` and `layers` are mappings from id (the config takes
    lists, in that order), a layer's `from` is its `variables`, and models take the defaults they leave out. The same
    goes for `stations`' `variables`, `networks` and `views`."""
    data = dict(data)
    for key in ("defaults", "variables", "layers", "models"):
        if key not in data:
            raise ConfigError(f"the config needs `{key}`")
    for key in ("variables", "layers"):
        if isinstance(data[key], dict):
            data[key] = [{"id": id_, **(value or {})} for id_, value in data[key].items()]
    layers = []
    for layer in data["layers"] or ():
        if isinstance(layer, dict) and "from" in layer:
            layer = dict(layer)
            source = layer.pop("from")
            layer["variables"] = [source] if isinstance(source, str) else source
        layers.append(layer)
    data["layers"] = layers
    defaults = data["defaults"] if isinstance(data["defaults"], dict) else {}
    models = []
    for model in data["models"] or ():
        if isinstance(model, dict):
            model = dict(model)
            gridded = (model.get("source") or {}).get("kind") != "uw_wrf"
            for key in ("start_times", "keep_runs", "lookback_hours") + (("region",) if gridded else ()):
                if key not in model and key in defaults:
                    model[key] = defaults[key]
            if "keep_runs" not in model:
                model["keep_runs"] = DEFAULT_KEEP_RUNS
            if "start_times" not in model:
                model["start_times"] = list(DEFAULT_START_TIMES)
        models.append(model)
    data["models"] = models
    if isinstance(data.get("stations"), dict):
        stations = dict(data["stations"])
        # `variables`, `networks` and `views` are mappings from id, in display order
        for key in ("variables", "networks", "views"):
            if isinstance(stations.get(key), dict):
                stations[key] = [{"id": id_, **(value or {})} for id_, value in stations[key].items()]
        data["stations"] = stations
    return data


def _format_error(exc: BaseException, type_: type | None) -> str:
    # our own checks already say what's wrong; cattrs' default would only say "invalid value"
    return str(exc) if isinstance(exc, ConfigError) else format_exception(exc, type_)
