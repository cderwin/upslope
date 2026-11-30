"""Map frames as PMTiles: pyramids drawn from a grid, value tiles, and paletted images."""

import io
from pathlib import Path

import numpy as np
from affine import Affine
from PIL import Image
from pmtiles.reader import MmapSource, Reader, all_tiles
from pyproj import CRS, Transformer

from upslope.models.uw_wrf.georegistration import WRF_LAMBERT_CRS
from upslope.raster import VALUES_NODATA, quantize
from upslope.sync.tiles import (
    MIN_FIELD_ZOOM,
    TILE_SIZE,
    Source,
    encode_codes,
    mosaic_transform,
    field_zoom,
    native_zoom,
    tile_range,
    value_zoom,
    write_field_tiles,
    write_image_tiles,
    write_value_tiles,
)

LAT_LON = CRS.from_epsg(4326).to_wkt()
LAMBERT = "+proj=lcc +lat_1=38.5 +lat_2=38.5 +lat_0=38.5 +lon_0=-97.5 +R=6371229 +units=m +no_defs"


def read_tiles(path: Path) -> tuple[dict, dict[tuple[int, int, int], np.ndarray]]:
    """An archive's header, and each tile decoded to RGBA."""
    with path.open("rb") as f:
        get = MmapSource(f)
        header = Reader(get).header()
        tiles = {zxy: np.asarray(Image.open(io.BytesIO(data)).convert("RGBA")) for zxy, data in all_tiles(get)}
    return header, tiles


def pixel_at(tiles: dict, zoom: int, lon: float, lat: float) -> np.ndarray:
    """The RGBA of the tile pixel at a point."""
    x, y = Transformer.from_crs("EPSG:4326", "EPSG:3857", always_xy=True).transform(lon, lat)
    col, row = (~mosaic_transform(zoom, 0, 0)) @ (x, y)
    tile = tiles[(zoom, int(col // TILE_SIZE), int(row // TILE_SIZE))]
    return tile[int(row % TILE_SIZE), int(col % TILE_SIZE)]


def lat_lon_field() -> Source:
    """0.25° cells over the Pacific Northwest: 10 °F in the west half, 60 °F in the east, with a missing corner."""
    values = np.full((20, 40), 10.0, dtype=np.float32)
    values[:, 20:] = 60.0
    values[:4, :4] = np.nan
    return Source(values, LAT_LON, Affine(0.25, 0, -126.0, 0, -0.25, 49.0), np.nan)


def test_native_zoom_follows_the_grids_resolution() -> None:
    assert native_zoom(lat_lon_field()) == 2  # 0.25°: about 28 km per pixel in Web Mercator
    x0, y0 = Transformer.from_crs("EPSG:4326", LAMBERT, always_xy=True).transform(-121.0, 46.5)
    lambert = Source(np.zeros((100, 100), dtype=np.float32), LAMBERT, Affine(3000, 0, x0, 0, -3000, y0), np.nan)
    assert native_zoom(lambert) == 5  # 3 km, like HRRR


def test_fields_are_drawn_a_zoom_past_their_grid_and_values_at_it() -> None:
    x0, y0 = Transformer.from_crs("EPSG:4326", LAMBERT, always_xy=True).transform(-121.0, 46.5)
    hrrr = Source(np.zeros((100, 100), dtype=np.float32), LAMBERT, Affine(3000, 0, x0, 0, -3000, y0), np.nan)
    assert (field_zoom(hrrr), value_zoom(hrrr)) == (6, 5)
    gfs = lat_lon_field()  # 0.25°: native zoom 2, drawn no shallower than MIN_FIELD_ZOOM
    assert (field_zoom(gfs), value_zoom(gfs)) == (MIN_FIELD_ZOOM, 2)


def test_tile_range_covers_bounds() -> None:
    cols, rows = tile_range((-20037508.34, -20037508.34, 20037508.34, 20037508.34), 1)
    assert (cols, rows) == (range(0, 2), range(0, 2))
    cols, rows = tile_range((0, 0, 1, 1), 3)  # just north-east of the origin
    assert (cols, rows) == (range(4, 5), range(3, 4))


def test_field_tiles_are_a_pyramid_of_the_colored_field(tmp_path: Path) -> None:
    palette = np.array([[0, 0, 255, 255], [255, 0, 0, 255]], dtype=np.uint8)

    def colorize(values: np.ndarray) -> np.ndarray:
        rgba = palette[(np.nan_to_num(values) > 35).astype(int)].copy()
        rgba[np.isnan(values), 3] = 0
        return rgba

    tileset = write_field_tiles(tmp_path / "t.pmtiles", lat_lon_field(), colorize, "test")
    # a coarse grid is drawn to at least MIN_FIELD_ZOOM, so it's interpolated rather than stretched
    assert (tileset.minzoom, tileset.maxzoom) == (0, MIN_FIELD_ZOOM)
    west, south, east, north = tileset.bounds
    assert abs(west + 126) < 0.05 and abs(east + 116) < 0.05 and abs(south - 44) < 0.05 and abs(north - 49) < 0.05
    header, tiles = read_tiles(tmp_path / "t.pmtiles")
    assert (header["min_zoom"], header["max_zoom"]) == (0, MIN_FIELD_ZOOM)
    assert {z for z, _, _ in tiles} == set(range(MIN_FIELD_ZOOM + 1))
    assert all(tile.shape == (TILE_SIZE, TILE_SIZE, 4) for tile in tiles.values())
    assert list(pixel_at(tiles, MIN_FIELD_ZOOM, -123.0, 46.5)) == [0, 0, 255, 255]  # west: cold
    assert list(pixel_at(tiles, MIN_FIELD_ZOOM, -118.0, 46.5)) == [255, 0, 0, 255]  # east: warm
    assert pixel_at(tiles, MIN_FIELD_ZOOM, -125.75, 48.75)[3] == 0  # the missing corner
    # tiles with nothing on them aren't stored: at the deepest zoom the region is a few tiles, not the world's 4096
    assert len([zxy for zxy in tiles if zxy[0] == MIN_FIELD_ZOOM]) < 12


def test_value_tiles_hold_the_codes_exactly(tmp_path: Path) -> None:
    field = lat_lon_field()
    codes = quantize(field.data, 0.1, 30.0)
    write_value_tiles(tmp_path / "v.pmtiles", Source(codes, field.crs, field.transform, VALUES_NODATA), 6, "test")
    header, tiles = read_tiles(tmp_path / "v.pmtiles")
    assert (header["min_zoom"], header["max_zoom"]) == (6, 6)
    for lon, lat, expected in [(-123.0, 46.5, 10.0), (-118.0, 46.5, 60.0)]:
        r, g, _, a = (int(v) for v in pixel_at(tiles, 6, lon, lat))
        assert a == 255 and ((r << 8 | g) - 32768) * 0.1 + 30.0 == np.float32(expected).item()
    assert pixel_at(tiles, 6, -125.75, 48.75)[3] == 0


def test_codes_encode_to_red_and_green() -> None:
    rgba = encode_codes(np.array([[-32767, 0, 32767, VALUES_NODATA]], dtype=np.int16))
    assert rgba[0, :, 3].tolist() == [255, 255, 255, 0]
    assert [(r << 8 | g) - 32768 for r, g in rgba[0, :3, :2].astype(int)] == [-32767, 0, 32767]


def test_image_tiles_keep_palette_colors_and_see_through_nodata(tmp_path: Path) -> None:
    indices = np.full((200, 300), 1, dtype=np.uint8)
    indices[:, :150] = 2
    indices[:20, :20] = 0  # nodata
    palette = np.zeros((256, 4), dtype=np.uint8)
    palette[1], palette[2] = (10, 20, 30, 255), (200, 100, 50, 255)
    transform = Affine(4000.0, 0, -600_000.0, 0, -4000.0, 1_000_000.0)
    tileset = write_image_tiles(tmp_path / "i.pmtiles", Source(indices, WRF_LAMBERT_CRS, transform, 0), palette, "test")
    _, tiles = read_tiles(tmp_path / "i.pmtiles")
    colors = {tuple(pixel) for tile in tiles.values() for pixel in tile.reshape(-1, 4) if pixel[3]}
    assert colors == {(10, 20, 30, 255), (200, 100, 50, 255)}  # nearest-neighbour: no blended colors
    assert tileset.maxzoom == native_zoom(Source(indices, WRF_LAMBERT_CRS, transform, 0))
