"""Map frames as tiles: a PMTiles archive of 512 px WebP tiles in Web Mercator per frame, which the map reads tile
by tile with HTTP range requests (see webapp/src/forecast/tiles.ts).

A frame's tiles run from zoom 0 to one zoom past the one whose pixels are about as fine as its grid, so bilinear
interpolation smooths its cells; the map stretches the deepest tiles beyond that. Each zoom is drawn straight from the source grid, so low zooms are
averages of the data rather than shrunken pictures of it. Tiles with nothing on them are left out.

Value tiles hold a frame's numbers for the map's value readout: one archive per frame at the grid's own resolution
only (nearest-neighbour, so each pixel is a cell's number), each pixel a 16-bit code in its red and green channels
(see `upslope.sync.manifest.ValueEncoding`).
"""

import io
import math
from collections.abc import Callable
from pathlib import Path

import numpy as np
from affine import Affine
from attrs import define
from PIL import Image
from pyproj import Transformer
from rasterio import session as rasterio_session
from rasterio.warp import Resampling, calculate_default_transform, reproject

from upslope.raster import VALUES_NODATA

# rasterio opens a GDAL environment inside each warp, and each builds a boto3 session (looking for AWS credentials)
# that takes longer than the warp itself. The sync never reads a raster from S3 through GDAL, so it goes without.
rasterio_session.boto3 = None

# Web Mercator: the map's projection
OUTPUT_CRS = "EPSG:3857"
TILE_SIZE = 512
# Half the width of the Web Mercator world, in metres
HALF_WORLD = math.pi * 6378137.0
# Gridded fields are drawn one zoom past their grid's resolution, so bilinear interpolation smooths the cells, but at
# least this deep, so a coarse grid's (GFS's 0.25°) colors don't blur where the map stretches its deepest tiles. Every
# zoom deeper is 4x the pixels to warp and encode over the whole domain.
MIN_FIELD_ZOOM = 4
# Deepest zoom drawn for anything; UW WRF's finest images are about 1 km per pixel
MAX_MAX_ZOOM = 9
# WebP effort: 0 (fast) to 6 (small). Tiles are paletted and compress well at a low effort.
WEBP_METHOD = 2


@define(frozen=True)
class Source:
    """A raster to draw tiles from.

    Attributes:
        data: Shaped (rows, cols).
        crs: Its CRS, as anything rasterio accepts.
        transform: Corner-based (col, row) -> `crs` coordinates.
        nodata: Value for cells with no data (NaN for float data).
    """

    data: np.ndarray
    crs: str
    transform: Affine
    nodata: float

    @property
    def shape(self) -> tuple[int, int]:
        rows, cols = self.data.shape
        return rows, cols


@define(frozen=True)
class TileSet:
    """Where a pyramid's tiles are.

    Attributes:
        bounds: (west, south, east, north) of the data, in degrees.
        minzoom: Shallowest zoom drawn.
        maxzoom: Deepest zoom drawn.
    """

    bounds: tuple[float, float, float, float]
    minzoom: int
    maxzoom: int


def mercator_bounds(source: Source) -> tuple[float, float, float, float]:
    """The source's extent in Web Mercator metres, (left, bottom, right, top): around its outline, whose edges may
    curve once reprojected."""
    rows, cols = source.shape
    edge = np.linspace(0, 1, 33)
    col = np.concatenate([edge * cols, np.full_like(edge, cols), (1 - edge) * cols, np.zeros_like(edge)])
    row = np.concatenate([np.zeros_like(edge), edge * rows, np.full_like(edge, rows), (1 - edge) * rows])
    a, b, c, d, e, f = source.transform[:6]
    xs, ys = Transformer.from_crs(source.crs, OUTPUT_CRS, always_xy=True).transform(a * col + b * row + c, d * col + e * row + f)
    return float(np.min(xs)), float(np.min(ys)), float(np.max(xs)), float(np.max(ys))


def native_zoom(source: Source) -> int:
    """The zoom whose tile pixels are about as fine as the source's cells (at the middle of its extent)."""
    rows, cols = source.shape
    left, top = source.transform @ (0, 0)
    right, bottom = source.transform @ (cols, rows)
    transform, _, _ = calculate_default_transform(
        source.crs, OUTPUT_CRS, cols, rows, left=min(left, right), bottom=min(top, bottom), right=max(left, right), top=max(top, bottom)
    )
    return max(0, math.ceil(math.log2(2 * HALF_WORLD / (TILE_SIZE * transform.a))))


def tile_range(bounds: tuple[float, float, float, float], zoom: int) -> tuple[range, range]:
    """The columns and rows of the tiles at `zoom` that cover Web Mercator `bounds` (left, bottom, right, top)."""
    n = 2**zoom
    size = 2 * HALF_WORLD / n
    left, bottom, right, top = bounds

    def span(low: float, high: float) -> range:
        # a tile that only touches the far edge isn't needed
        first = min(n - 1, max(0, math.floor(low)))
        return range(first, max(first, min(n - 1, math.ceil(high) - 1)) + 1)

    return span((left + HALF_WORLD) / size, (right + HALF_WORLD) / size), span((HALF_WORLD - top) / size, (HALF_WORLD - bottom) / size)


def mosaic_transform(zoom: int, col: int, row: int) -> Affine:
    """Pixel -> Web Mercator transform of a raster whose top-left pixel is that of tile (zoom, col, row)."""
    pixel = 2 * HALF_WORLD / (2**zoom * TILE_SIZE)
    return Affine(pixel, 0, -HALF_WORLD + col * TILE_SIZE * pixel, 0, -pixel, HALF_WORLD - row * TILE_SIZE * pixel)


def warp(source: Source, zoom: int, cols: range, rows: range, resampling: Resampling, dtype: str | None = None) -> np.ndarray:
    """The source drawn onto the pixels of tiles `cols` x `rows` at `zoom`, as one raster."""
    out = np.full((len(rows) * TILE_SIZE, len(cols) * TILE_SIZE), source.nodata, dtype=dtype or source.data.dtype)
    reproject(
        source=source.data,
        destination=out,
        src_transform=source.transform,
        src_crs=source.crs,
        src_nodata=source.nodata,
        dst_transform=mosaic_transform(zoom, cols.start, rows.start),
        dst_crs=OUTPUT_CRS,
        dst_nodata=source.nodata,
        resampling=resampling,
    )
    return out


def encode_webp(rgba: np.ndarray) -> bytes:
    """A (rows, cols, 4) uint8 tile as lossless WebP; `exact` keeps the color of transparent pixels (value tiles)."""
    buffer = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buffer, "WEBP", lossless=True, quality=100, method=WEBP_METHOD, exact=True)
    return buffer.getvalue()


def _lonlat_bounds(bounds: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    left, bottom, right, top = bounds
    to_lonlat = Transformer.from_crs(OUTPUT_CRS, "EPSG:4326", always_xy=True)
    west, south = to_lonlat.transform(left, bottom)
    east, north = to_lonlat.transform(right, top)
    return round(west, 5), round(south, 5), round(east, 5), round(north, 5)


def _cut(rgba: np.ndarray, zoom: int, cols: range, rows: range) -> list[tuple[int, bytes]]:
    """A mosaic's tiles that have anything on them, as (tile id, WebP)."""
    from pmtiles.tile import zxy_to_tileid

    tiles = []
    for j, row in enumerate(rows):
        for i, col in enumerate(cols):
            tile = rgba[j * TILE_SIZE:(j + 1) * TILE_SIZE, i * TILE_SIZE:(i + 1) * TILE_SIZE]
            if tile[..., 3].any():
                tiles.append((zxy_to_tileid(zoom, col, row), encode_webp(np.ascontiguousarray(tile))))
    return tiles


def write_tiles(
    path: Path,
    source: Source,
    draw: Callable[[np.ndarray], np.ndarray],
    zooms: range,
    resampling: Callable[[int], Resampling],
    name: str,
    dtype: str | None = None,
) -> TileSet:
    """Draw a source's tiles at each of `zooms` and write them to a PMTiles archive.

    Args:
        path: Archive to write.
        source: What to draw.
        draw: Turns warped source pixels (rows, cols) into RGBA pixels (rows, cols, 4); alpha 0 is nothing.
        zooms: Zooms to draw.
        resampling: How to warp the source to a zoom.
        name: The archive's name, in its metadata.
        dtype: Type to warp into, if not the source's (e.g. float32 for averaging integers).

    Returns:
        Where the tiles are.
    """
    from pmtiles.tile import Compression, TileType, zxy_to_tileid
    from pmtiles.writer import Writer

    import rasterio

    bounds = mercator_bounds(source)
    tiles: list[tuple[int, bytes]] = []
    with rasterio.Env():
        for zoom in zooms:
            cols, rows = tile_range(bounds, zoom)
            tiles.extend(_cut(draw(warp(source, zoom, cols, rows, resampling(zoom), dtype)), zoom, cols, rows))
    if not tiles:
        # nothing to draw (no rain anywhere, say): one transparent tile keeps it a valid archive
        cols, rows = tile_range(bounds, zooms.start)
        empty = encode_webp(np.zeros((TILE_SIZE, TILE_SIZE, 4), dtype=np.uint8))
        tiles.append((zxy_to_tileid(zooms.start, cols.start, rows.start), empty))
    west, south, east, north = _lonlat_bounds(bounds)
    with path.open("wb") as f:
        writer = Writer(f)
        for tile_id, data in sorted(tiles):
            writer.write_tile(tile_id, data)
        writer.finalize(
            {
                "tile_type": TileType.WEBP,
                "tile_compression": Compression.NONE,
                "min_zoom": zooms.start,
                "max_zoom": zooms.stop - 1,
                "min_lon_e7": int(west * 1e7),
                "min_lat_e7": int(south * 1e7),
                "max_lon_e7": int(east * 1e7),
                "max_lat_e7": int(north * 1e7),
                "center_zoom": zooms.stop - 1,
                "center_lon_e7": int((west + east) / 2 * 1e7),
                "center_lat_e7": int((south + north) / 2 * 1e7),
            },
            {"name": name},
        )
    return TileSet((west, south, east, north), zooms.start, zooms.stop - 1)


def field_zoom(source: Source) -> int:
    """The deepest zoom a gridded frame's map tiles are drawn at: one past its grid's resolution."""
    return min(MAX_MAX_ZOOM, max(MIN_FIELD_ZOOM, native_zoom(source) + 1))


def value_zoom(source: Source) -> int:
    """The zoom a gridded frame's value tiles are at: its grid's resolution, since they're nearest-neighbour."""
    return min(MAX_MAX_ZOOM, native_zoom(source))


def write_field_tiles(path: Path, values: Source, colorize: Callable[[np.ndarray], np.ndarray], name: str) -> TileSet:
    """A gridded field's map tiles: smooth (bilinear) at and beyond its grid's resolution, averaged below it.

    Args:
        path: Archive to write.
        values: The field, float32 with NaN where there's no data.
        colorize: Values (rows, cols) -> RGBA (rows, cols, 4).
        name: The archive's name.
    """
    native = native_zoom(values)
    deepest = field_zoom(values)
    return write_tiles(
        path, values, colorize, range(0, deepest + 1),
        lambda zoom: Resampling.bilinear if zoom >= native else Resampling.average, name,
    )


def encode_codes(codes: np.ndarray) -> np.ndarray:
    """int16 value codes as RGBA: the code plus 32768 in red (high byte) and green (low byte); no data transparent."""
    shifted = codes.astype(np.int32) + 32768
    rgba = np.zeros((*codes.shape, 4), dtype=np.uint8)
    rgba[..., 0] = shifted >> 8
    rgba[..., 1] = shifted & 0xFF
    rgba[..., 3] = np.where(codes == VALUES_NODATA, 0, 255)
    return rgba


def write_value_tiles(path: Path, codes: Source, zoom: int, name: str) -> TileSet:
    """A gridded field's value tiles at one zoom: its int16 codes, nearest-neighbour so each pixel is a real cell's.

    Args:
        path: Archive to write.
        codes: The codes (`upslope.raster.quantize`), `VALUES_NODATA` where there's no data.
        zoom: The zoom to draw them at (`value_zoom`).
        name: The archive's name.
    """
    return write_tiles(path, codes, encode_codes, range(zoom, zoom + 1), lambda _: Resampling.nearest, name)


def write_image_tiles(path: Path, indices: Source, palette: np.ndarray, name: str) -> TileSet:
    """A paletted image's map tiles (UW WRF): palette indices warped nearest-neighbour, so colors are never blended.

    Args:
        path: Archive to write.
        indices: Palette indices (uint8), `nodata` for pixels outside the image.
        palette: RGBA for each of the 256 indices, shaped (256, 4); the nodata index is transparent.
        name: The archive's name.
    """
    deepest = min(MAX_MAX_ZOOM, native_zoom(indices))
    return write_tiles(path, indices, lambda pixels: palette[pixels], range(0, deepest + 1), lambda _: Resampling.nearest, name)
