"""The part of a model's grid that covers its region: which rows and columns to read, and where they sit.

Shared by every gridded source (dynamical.org datasets, Open-Meteo files): a region in degrees becomes a window of
the grid's own cells, in whatever projection the grid uses, with a margin so warping and interpolation have data at
its edges. A region reaching past the grid is cut to it.
"""

from typing import TYPE_CHECKING

import numpy as np
from affine import Affine
from attrs import define
from pyproj import Transformer

if TYPE_CHECKING:
    import xarray as xr

# Grid cells read beyond the region on each side, so warping and interpolation have data at the edges
REGION_MARGIN_CELLS = 2


@define(frozen=True)
class GridWindow:
    """The part of a dataset's grid that covers a model's region, ready to place on a map.

    Attributes:
        y_dim: Name of the grid's row dimension (e.g. `latitude` or `y`).
        x_dim: Name of the grid's column dimension.
        rows: Row indices of the window.
        cols: Column indices of the window.
        flip: Rows run south to north in the dataset, so reads are reversed to put north up.
        transform: Corner-based (col, row) -> `crs` coordinates, for the north-up window.
        crs: The grid's CRS, as WKT.
    """

    y_dim: str
    x_dim: str
    rows: slice
    cols: slice
    flip: bool
    transform: Affine
    crs: str


def _spacing(coords: np.ndarray, name: str) -> float:
    steps = np.diff(coords)
    if not steps.size or not np.allclose(steps, steps[0], rtol=1e-4):
        raise ValueError(f"grid coordinate {name} isn't regularly spaced")
    return float(steps[0])


def _span(coords: np.ndarray, low: float, high: float, name: str) -> slice:
    inside = np.nonzero((coords >= low) & (coords <= high))[0]
    if not inside.size:
        raise ValueError(f"the region is outside the grid along {name}")
    return slice(int(inside.min()), int(inside.max()) + 1)


def grid_window(dataset: "xr.Dataset", region: tuple[float, float, float, float], reference: str) -> GridWindow:
    """Find the window of a dataset's grid covering a region, with a margin of a few cells.

    Works for any grid with regularly spaced 1-D coordinates in the CRS of its `spatial_ref`: latitude and
    longitude, or projected x and y (e.g. HRRR's Lambert conformal grid).

    Args:
        dataset: Forecast dataset.
        region: (west, south, east, north) in degrees.
        reference: A variable on the grid, whose last two dimensions are its rows and columns.

    Returns:
        The window. Raises ValueError if the grid is irregular or doesn't cover the region.
    """
    y_dim, x_dim = dataset[reference].dims[-2:]
    xs = dataset[x_dim].values.astype(np.float64)
    ys = dataset[y_dim].values.astype(np.float64)
    return window_from_coords(xs, ys, dataset["spatial_ref"].attrs["crs_wkt"], region, str(y_dim), str(x_dim))


def window_from_coords(
    xs: np.ndarray, ys: np.ndarray, crs: str, region: tuple[float, float, float, float], y_dim: str = "y", x_dim: str = "x"
) -> GridWindow:
    """Find the window of a grid covering a region, from its cell-centre coordinates (see `grid_window`).

    Args:
        xs: Column coordinates in `crs`, regularly spaced and increasing.
        ys: Row coordinates in `crs`, regularly spaced (either direction).
        crs: The grid's CRS, as WKT.
        region: (west, south, east, north) in degrees.
        y_dim: Name of the row dimension.
        x_dim: Name of the column dimension.

    Returns:
        The window. Raises ValueError if the grid is irregular or doesn't cover the region.
    """
    dx, dy = _spacing(xs, x_dim), _spacing(ys, y_dim)
    if dx <= 0:
        raise ValueError(f"grid coordinate {x_dim} must increase")

    # the region's outline, densified so curved edges in the grid's projection are covered
    west, south, east, north = region
    t = np.linspace(0.0, 1.0, 64)
    lons = np.concatenate([west + (east - west) * t, np.full_like(t, east), east - (east - west) * t, np.full_like(t, west)])
    lats = np.concatenate([np.full_like(t, south), south + (north - south) * t, np.full_like(t, north), north - (north - south) * t])
    px, py = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(lons, lats)
    margin_x, margin_y = REGION_MARGIN_CELLS * abs(dx), REGION_MARGIN_CELLS * abs(dy)
    cols = _span(xs, np.min(px) - margin_x, np.max(px) + margin_x, x_dim)
    rows = _span(ys, np.min(py) - margin_y, np.max(py) + margin_y, y_dim)

    left = xs[cols.start] - dx / 2
    if dy < 0:  # north to south already
        transform = Affine(dx, 0.0, left, 0.0, dy, ys[rows.start] - dy / 2)
        return GridWindow(y_dim, x_dim, rows, cols, False, transform, crs)
    transform = Affine(dx, 0.0, left, 0.0, -dy, ys[rows.stop - 1] + dy / 2)
    return GridWindow(y_dim, x_dim, rows, cols, True, transform, crs)
