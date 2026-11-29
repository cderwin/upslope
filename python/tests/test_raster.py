"""Shared raster steps: a grid's footprint, and values as int16 codes."""

import numpy as np
from affine import Affine

from upslope.models.uw_wrf.georegistration import WRF_LAMBERT_CRS
from upslope.raster import FOOTPRINT_POINTS_PER_EDGE, VALUES_NODATA, footprint, quantize


def test_quantize_rounds_clamps_and_marks_no_data() -> None:
    codes = quantize(np.array([1.04, 1.06, np.nan, 1e9, -1e9]), step=0.1, offset=1.0)
    assert codes.dtype == np.int16
    assert list(codes) == [0, 1, VALUES_NODATA, 32767, -32767]


def test_footprint_traces_the_grids_edges() -> None:
    """A lat/lon grid's footprint is its rectangle, clockwise from the top-left, each edge densified."""
    transform = Affine(0.25, 0.0, -125.0, 0.0, -0.25, 49.0)
    ring = footprint("EPSG:4326", transform, 40, 20)
    n = FOOTPRINT_POINTS_PER_EDGE
    assert len(ring) == 4 * n
    assert [ring[0], ring[n], ring[2 * n], ring[3 * n]] == [(-125.0, 49.0), (-115.0, 49.0), (-115.0, 44.0), (-125.0, 44.0)]
    assert all(lat == 49.0 for _, lat in ring[:n]) and all(lon == -115.0 for lon, _ in ring[n : 2 * n])


def test_footprint_follows_a_projected_grid() -> None:
    """A Lambert grid's edges aren't lines of latitude: the top edge's points don't all share one."""
    transform = Affine(4000.0, 0.0, -1_000_000.0, 0.0, -4000.0, 1_000_000.0)
    ring = footprint(WRF_LAMBERT_CRS, transform, 500, 500)
    top = [lat for _, lat in ring[:FOOTPRINT_POINTS_PER_EDGE]]
    assert max(top) - min(top) > 0.1
