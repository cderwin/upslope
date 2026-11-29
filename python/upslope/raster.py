"""Raster steps the archive and the map share: a grid's outline on the map, and storing numbers as int16 codes."""

import numpy as np
from affine import Affine
from pyproj import Transformer

# Points along each edge of a footprint: enough to follow an edge that reprojection curves
FOOTPRINT_POINTS_PER_EDGE = 16
# The int16 code for no data
VALUES_NODATA = -32768


def footprint(src_crs: str, src_transform: Affine, width: int, height: int) -> list[tuple[float, float]]:
    """The outline of a raster's grid in (lon, lat): where a warped frame has data, as opposed to the nodata
    that warping leaves around it.

    Args:
        src_crs: CRS of the grid.
        src_transform: Transform from corner-based (col, row) to `src_crs` coordinates.
        width: Grid columns.
        height: Grid rows.

    Returns:
        (lon, lat) pairs rounded to 5 places, clockwise from the top-left corner along the top edge, each
        edge densified so it stays true once reprojected; the ring isn't closed.
    """
    step = np.arange(FOOTPRINT_POINTS_PER_EDGE) / FOOTPRINT_POINTS_PER_EDGE
    n = FOOTPRINT_POINTS_PER_EDGE
    cols = np.concatenate([step * width, np.full(n, width), (1 - step) * width, np.zeros(n)])
    rows = np.concatenate([np.zeros(n), step * height, np.full(n, height), (1 - step) * height])
    a, b, c, d, e, f = src_transform[:6]
    xs, ys = a * cols + b * rows + c, d * cols + e * rows + f
    lons, lats = Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True).transform(xs, ys)
    return [(round(float(lon), 5), round(float(lat), 5)) for lon, lat in zip(lons, lats)]


def quantize(values: np.ndarray, step: float, offset: float) -> np.ndarray:
    """Values as int16 codes: `round((v - offset) / step)`, clamped to -32767..32767, with NaN as `VALUES_NODATA`.

    Args:
        values: Values of any shape; NaN (or infinite) where there's no data.
        step: Value of one code.
        offset: Value of code 0.

    Returns:
        The codes, shaped like `values`.
    """
    missing = ~np.isfinite(values)
    codes = np.clip(np.rint((np.where(missing, offset, values) - offset) / step), -32767, 32767).astype(np.int16)
    codes[missing] = VALUES_NODATA
    return codes
