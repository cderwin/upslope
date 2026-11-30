"""Drawing map frames as tiles: a gridded layer from an archived run on local disk, or one UW WRF image.

These run in worker processes (see `upslope.sync.driver`), so they take and return only paths and small,
picklable values: the arrays never cross a process boundary.
"""

from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from affine import Affine
from attrs import define

from upslope.archive.grid import RegionGrid
from upslope.archive.point import _array
from upslope.config import MapLayer
from upslope.raster import VALUES_NODATA, footprint, quantize
from upslope.sync.scales import SCALES, convert
from upslope.sync.tiles import Source, TileSet, value_zoom, write_field_tiles, write_image_tiles, write_value_tiles


@define(frozen=True)
class DrawnFrame:
    """One forecast hour's files, on local disk.

    Attributes:
        hour: Forecast hour.
        tiles: Its map tiles (PMTiles).
        values: Its value tiles, for layers with numbers.
    """

    hour: int
    tiles: Path
    values: Path | None = None


@define(frozen=True)
class DrawnLayer:
    """A layer's frames, drawn.

    Attributes:
        id: Layer id.
        tiles: Where the tiles are (the same for every frame).
        extent: Outline of the source grid, (lon, lat) pairs clockwise from the top-left corner.
        frames: The frames, in hour order.
        values_zoom: The zoom of the frames' value tiles, if they have them.
    """

    id: str
    tiles: TileSet
    extent: list[tuple[float, float]]
    frames: list[DrawnFrame]
    values_zoom: int | None = None


class ArchivedRun:
    """An archived run on local disk (see `upslope.archive.writer`), read variable by variable."""

    def __init__(self, path: Path) -> None:
        import zarr
        import zarr.storage

        self.group = zarr.open_group(zarr.storage.LocalStore(path, read_only=True), mode="r", zarr_format=3, use_consolidated=True)
        spatial_ref = _array(self.group, "spatial_ref").attrs
        shape = (_array(self.group, "y").shape[0], _array(self.group, "x").shape[0])
        self.grid = RegionGrid.from_attributes(str(spatial_ref["crs_wkt"]), str(spatial_ref["GeoTransform"]), shape)
        self.leads = [int(lead) for lead in np.asarray(_array(self.group, "lead_time")[:])]
        self.init_time = datetime.fromisoformat(str(self.group.attrs["init_time"])).astimezone(UTC)
        self._codes: dict[str, np.ndarray] = {}

    def has(self, variable: str) -> bool:
        return variable in self.group

    def at(self, variable: str, lead: int) -> np.ndarray:
        """A variable at one lead time, decoded to float32 in its units; NaN where there's no data."""
        codes = self._codes.get(variable)
        if codes is None:
            # every lead time at once: a layer reads most of them, and a shard holds them together
            codes = self._codes[variable] = np.asarray(_array(self.group, variable)[:])
        attrs = _array(self.group, variable).attrs
        frame = codes[self.leads.index(lead)]
        values = frame.astype(np.float32) * np.float32(str(attrs["scale_factor"])) + np.float32(str(attrs["add_offset"]))
        values[frame == VALUES_NODATA] = np.nan
        return values


def _total(run: ArchivedRun, variable: str, leads: list[int]) -> np.ndarray:
    """A sum variable's amounts over `leads`, added up; NaN where none of them has data."""
    rows, cols = run.grid.shape
    total = np.zeros((rows, cols), dtype=np.float32)
    seen = np.zeros((rows, cols), dtype=bool)
    for lead in leads:
        amount = run.at(variable, lead)
        present = np.isfinite(amount)
        total[present] += amount[present]
        seen |= present
    total[~seen] = np.nan
    return total


def field_at(run: ArchivedRun, layer: MapLayer, hour: int) -> np.ndarray:
    """A gridded layer's field at a forecast hour, in the archive's units (see `upslope.config.Layer.derive`)."""
    definition = layer.layer
    variables = definition.variables
    match definition.derive:
        case "value":
            return run.at(variables[0], hour)
        case "wind_speed":
            return np.hypot(run.at(variables[0], hour), run.at(variables[1], hour))
        case "sum":
            assert definition.hours is not None
            return _total(run, variables[0], [lead for lead in run.leads if hour - definition.hours < lead <= hour])
        case "accumulated":
            return _total(run, variables[0], [lead for lead in run.leads if 0 < lead <= hour])
    raise ValueError(f"unknown derivation {definition.derive!r}")


def _palette(colormap: dict[int, tuple[int, int, int, int]]) -> np.ndarray:
    palette = np.zeros((256, 4), dtype=np.uint8)
    for index, rgba in colormap.items():
        palette[index] = rgba
    return palette


def draw_gridded_layer(run_path: Path, layer: MapLayer, units: str, out: Path) -> DrawnLayer:
    """Draw every hour of a gridded layer from an archived run (blocking; runs in a worker process).

    Args:
        run_path: The archived run's store on local disk.
        layer: The layer (one of the model's map layers).
        units: The archive units of the variables it's drawn from (all the same).
        out: Folder to write its files in.

    Returns:
        The layer's frames. Raises KeyError if the run lacks a variable the layer needs.
    """
    definition = layer.layer
    assert definition.scale is not None and definition.values is not None
    run = ArchivedRun(run_path)
    if missing := [variable for variable in definition.variables if not run.has(variable)]:
        raise KeyError(f"the run has no {', '.join(missing)}")
    scale = SCALES[definition.scale]
    palette = _palette(scale.colormap())
    quantization = definition.values
    grid = run.grid
    rows, cols = grid.shape
    extent = footprint(grid.crs, grid.transform, cols, rows)
    out.mkdir(parents=True, exist_ok=True)

    def colorize(values: np.ndarray) -> np.ndarray:
        return palette[scale.colorize(values)]

    frames: list[DrawnFrame] = []
    tiles: TileSet | None = None
    zoom: int | None = None
    for hour in layer.hours:
        values = convert(field_at(run, layer, hour), units, scale).astype(np.float32)
        source = Source(values, grid.crs, grid.transform, np.nan)
        tiles_path, values_path = out / f"{hour:03d}.pmtiles", out / f"{hour:03d}.values.pmtiles"
        tiles = write_field_tiles(tiles_path, source, colorize, f"{layer.id} +{hour}h")
        codes = Source(quantize(values, quantization.step, quantization.offset), grid.crs, grid.transform, VALUES_NODATA)
        zoom = value_zoom(source)
        write_value_tiles(values_path, codes, zoom, f"{layer.id} +{hour}h values")
        frames.append(DrawnFrame(hour, tiles_path, values_path))
    assert tiles is not None
    return DrawnLayer(layer.id, tiles, extent, frames, zoom)


def draw_image(image: Path, crs: str, transform: Affine, out: Path, name: str) -> tuple[TileSet, list[tuple[float, float]]]:
    """Draw one UW WRF image's tiles (blocking; runs in a worker process).

    Args:
        image: The image (a paletted GIF).
        crs: The CRS it's placed in.
        transform: Its pixel -> `crs` placement (see `upslope.models.uw_wrf.georegistration.Registration`).
        out: The tiles' archive to write.
        name: The archive's name.

    Returns:
        Where the tiles are, and the image's outline.
    """
    import rasterio

    from upslope.models.uw_wrf.georegistration import unused_palette_index

    with rasterio.open(image) as src:
        indices = src.read(1)
        try:
            colormap = src.colormap(1)
        except ValueError:
            colormap = {}
        nodata = int(src.nodata) if src.nodata is not None else unused_palette_index(indices)
    palette = _palette({index: tuple(rgba) for index, rgba in colormap.items()})
    palette[nodata] = (0, 0, 0, 0)
    rows, cols = indices.shape
    tiles = write_image_tiles(out, Source(indices, crs, transform, nodata), palette, name)
    return tiles, footprint(crs, transform, cols, rows)

