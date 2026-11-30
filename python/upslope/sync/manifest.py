"""What the sync writes for the map, in the public bucket: each run's manifest, each model's `latest.json`, the
`index.json` of every model's runs, and the sync's health (`status.json`)."""

import hashlib
from datetime import datetime, timedelta
from typing import Literal, Self

from attrs import define, field
from cattrs.preconf.json import make_converter

converter = make_converter()


def run_path(initialized: datetime) -> str:
    """A run's folder under its model's prefix, e.g. `2026/10/29/0000Z` (open-meteo style)."""
    return f"{initialized:%Y/%m/%d/%H%M}Z"


def content_digest(data: bytes) -> str:
    """A short hash of a file's content, to name it by: a new file always gets a new name."""
    return hashlib.sha256(data).hexdigest()[:16]


def tiles_name(valid: datetime, digest: str) -> str:
    """A frame's tiles file name: its valid time in UTC (open-meteo style) and content digest, e.g.
    `2026-10-29T0600-3f9a1c2b7d4e5f60.pmtiles`. Browsers cache frames for good, so a redrawn frame needs a new
    name."""
    return f"{valid:%Y-%m-%dT%H%M}-{digest}.pmtiles"


def values_name(valid: datetime, digest: str) -> str:
    """A frame's value tiles file name, beside its tiles: e.g. `2026-10-29T0600-9b0e4d7a1c2f3e45.values.pmtiles`."""
    return f"{valid:%Y-%m-%dT%H%M}-{digest}.values.pmtiles"


def valid_time(initialized: datetime, hour: int) -> datetime:
    """The time a forecast hour is valid for."""
    return initialized + timedelta(hours=hour)


@define
class Frame:
    """One forecast hour of a layer.

    Attributes:
        hour: Forecast hour.
        valid: Time the frame is valid for (UTC): the run's initialization time plus `hour`.
        tiles: The frame's map tiles (a PMTiles archive of 512 px WebP tiles in Web Mercator), relative to the run's
            folder, e.g. `surface-temp/2026-10-29T0600-3f9a1c2b7d4e5f60.pmtiles`.
        values: Its value tiles (see `ValueEncoding`), for layers with numbers.
    """

    hour: int
    valid: datetime
    tiles: str
    values: str | None = None


@define
class LegendStop:
    """One color of a layer's scale.

    Attributes:
        value: Value (in the legend's units) the color starts at.
        color: CSS hex color, e.g. `#1f78b4`.
    """

    value: float
    color: str


@define
class Legend:
    """How to read a layer's colors, for layers whose colors the sync chose.

    Attributes:
        units: Display units of the values, e.g. `°F`.
        stops: Colors in increasing value order; each applies from its value up to the next one's.
        decimals: Decimal places to show values with.
        continuous: The stops are fine steps along a ramp, so the legend draws a gradient (labelled at `ticks`)
            rather than a swatch per stop.
        ticks: Values to label a continuous legend at; None to label every stop.
    """

    units: str
    stops: list[LegendStop]
    decimals: int = 0
    continuous: bool = False
    ticks: list[float] | None = None


@define
class ValueEncoding:
    """How a layer's value tiles store numbers.

    Each frame's value tiles are a PMTiles archive of lossless WebP tiles at one zoom (`zoom`, the grid's own
    resolution), on the same tile grid as its map tiles. A pixel with alpha 0 has no data; otherwise its red and green channels hold a 16-bit
    code `n = r * 256 + g`, and the value is `(n - 32768) * scale + offset`, in the legend's units.

    Attributes:
        scale: Value of one code (the layer's quantization step).
        offset: Value of code 32768.
        zoom: The zoom of the value tiles.
    """

    scale: float
    offset: float
    zoom: int


@define
class RunLayer:
    """A layer of one model run, as a sequence of map-ready frames.

    Attributes:
        id: Layer id, e.g. `surface-temp`.
        name: Display name.
        fingerprint: The config's fingerprint for the layer when it was drawn (`MapLayer.fingerprint`).
        hours: Every forecast hour the layer has.
        bounds: (west, south, east, north) of its tiles, in degrees.
        minzoom: The shallowest zoom its tiles have.
        maxzoom: The deepest; the map stretches these tiles beyond it.
        extent: Outline of the data, (lon, lat) pairs clockwise from the top-left corner: the source grid's edges
            in its native projection.
        frames: Its frames, in hour order.
        maptype: Annotation maptype the frames were georegistered with (UW WRF only).
        legend: How to read the frames' colors; None for images that carry their own legend (UW WRF).
        values: Encoding of the frames' value tiles, if they have them.
    """

    id: str
    name: str
    fingerprint: str
    hours: list[int]
    bounds: tuple[float, float, float, float]
    minzoom: int
    maxzoom: int
    extent: list[tuple[float, float]]
    frames: list[Frame] = field(factory=list)
    maptype: str | None = None
    legend: Legend | None = None
    values: ValueEncoding | None = None


@define
class RunManifest:
    """A model run's layers: `forecasts/<model>/<run path>/manifest.json`, written once every layer is drawn.

    Attributes:
        model: Model id, e.g. `uwwrf_4km`.
        name: Model display name.
        initialized: Run initialization time (UTC).
        registration_revision: For UW WRF, the revision of the published annotations the frames were placed with;
            None for other models.
        updated_at: When the manifest was written.
        layers: The run's layers, in display order.
        attribution: Credit for the data, to show with it (e.g. a CC BY license's attribution).
    """

    model: str
    name: str
    initialized: datetime
    registration_revision: int | None
    updated_at: datetime
    layers: list[RunLayer] = field(factory=list)
    attribution: str | None = None

    @property
    def path(self) -> str:
        """The run's folder under its model's prefix."""
        return run_path(self.initialized)

    def layer(self, layer_id: str) -> RunLayer | None:
        """Look up a layer by id."""
        return next((layer for layer in self.layers if layer.id == layer_id), None)

    def to_json(self) -> bytes:
        return converter.dumps(self).encode()

    @classmethod
    def from_json(cls, data: bytes | str) -> Self:
        return converter.loads(data, cls)


@define
class RunPointer:
    """Points at one of a model's runs: `forecasts/<model>/latest.json`.

    Attributes:
        model: Model id.
        initialized: Run initialization time (UTC).
        path: The run's folder under the model's prefix, e.g. `2026/10/29/0000Z`.
        updated_at: When the pointer was written.
    """

    model: str
    initialized: datetime
    path: str
    updated_at: datetime

    @classmethod
    def to(cls, manifest: RunManifest, now: datetime) -> Self:
        return cls(manifest.model, manifest.initialized, manifest.path, now)

    def to_json(self) -> bytes:
        return converter.dumps(self).encode()

    @classmethod
    def from_json(cls, data: bytes | str) -> Self:
        return converter.loads(data, cls)


@define
class ModelIndex:
    """One model's entry in the index: its newest run and the runs kept.

    Attributes:
        id: Model id.
        latest: `latest.json`, or None if no run has been drawn.
        runs: Initialization times (UTC) of the runs that have a manifest, newest first.
    """

    id: str
    latest: RunPointer | None = None
    runs: list[datetime] = field(factory=list)


@define
class ForecastIndex:
    """Every model's newest run and kept runs in one object: `forecasts/index.json`.

    The sync writes it after each model's check, from that model's files in storage, so the server can read one
    object instead of listing every model's runs. The per-model files stay the source of truth.

    Attributes:
        models: Each map model's entry, in config order.
        updated_at: When the index was last written.
    """

    models: list[ModelIndex] = field(factory=list)
    updated_at: datetime | None = None

    def model(self, model_id: str) -> ModelIndex | None:
        """Look up a model's entry by id."""
        return next((model for model in self.models if model.id == model_id), None)

    def to_json(self) -> bytes:
        return converter.dumps(self).encode()

    @classmethod
    def from_json(cls, data: bytes | str) -> Self:
        return converter.loads(data, cls)


ModelState = Literal["ok", "skipped", "failed"]


@define
class ModelSyncStatus:
    """What the sync's last finished check did for one model.

    Attributes:
        id: Model id.
        state: `ok` (checked, whether or not anything was new), `skipped` (it can't sync now: still busy from an
            earlier check, or no annotations are published) or `failed`.
        archived: Runs archived in the check, as `YYYY-MM-DD HHZ`.
        drawn: The run whose map frames were drawn in the check, if any.
        frames: Map frames drawn.
        error: Why the model failed or was skipped.
        warnings: What was left out (variables the upstream lacks, lead times off the axis, missing terrain).
        seconds: How long the model took.
    """

    id: str
    state: ModelState
    archived: list[str] = field(factory=list)
    drawn: str | None = None
    frames: int = 0
    error: str | None = None
    warnings: list[str] = field(factory=list)
    seconds: float = 0.0


@define
class SyncStatus:
    """The sync's health: `forecasts/status.json`, written as each check starts and finishes.

    Attributes:
        state: `running` (a check is under way), `ok` (the last check finished and no model failed) or `failed`
            (the last check failed, as a whole or for some model).
        check: The check's number since the sync started, as its log lines are tagged (`[check 12]`).
        started_at: When the current or last check started.
        overdue_after: When to suspect the sync is stuck or down: the running check's time limit, or a little after
            the next check is due.
        finished_at: When the last check finished; None while one is running.
        next_check_at: When the next check is due; None while one is running.
        last_success_at: When a check last finished with no model failing.
        consecutive_failures: Failed checks in a row.
        error: Why the check as a whole failed (e.g. it hit its time limit).
        models: Each model's outcome in the last finished check.
    """

    state: Literal["running", "ok", "failed"]
    check: int
    started_at: datetime
    overdue_after: datetime
    finished_at: datetime | None = None
    next_check_at: datetime | None = None
    last_success_at: datetime | None = None
    consecutive_failures: int = 0
    error: str | None = None
    models: list[ModelSyncStatus] = field(factory=list)

    def to_json(self) -> bytes:
        return converter.dumps(self).encode()

    @classmethod
    def from_json(cls, data: bytes | str) -> Self:
        return converter.loads(data, cls)
