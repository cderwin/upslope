"""Finding the part of a model's grid that covers its region, and opening dynamical.org datasets."""

import httpx
import numpy as np
import pytest
import xarray as xr
from pyproj import CRS, Transformer

from upslope.archive.sources.catalog import anonymous_credentials, store_url
from upslope.archive.window import grid_window

REGION = (-126.0, 44.0, -116.0, 49.0)
LAMBERT = "+proj=lcc +lat_1=38.5 +lat_2=38.5 +lat_0=38.5 +lon_0=-97.5 +R=6371229 +units=m +no_defs"


def lat_lon_dataset() -> xr.Dataset:
    """A dataset like GFS's: latitude north to south, longitude west to east."""
    lats, lons = np.arange(52.0, 38.0, -0.5), np.arange(-132.0, -108.0, 0.5)
    data = np.zeros((1, 1, len(lats), len(lons)), dtype=np.float32)
    return xr.Dataset(
        {"temperature_2m": (("init_time", "lead_time", "latitude", "longitude"), data)},
        coords={"latitude": lats, "longitude": lons, "spatial_ref": ((), 0, {"crs_wkt": CRS.from_epsg(4326).to_wkt()})},
    )


def lambert_dataset() -> xr.Dataset:
    """A dataset like HRRR's: a Lambert conformal grid with y increasing (south to north)."""
    x0, y0 = Transformer.from_crs("EPSG:4326", LAMBERT, always_xy=True).transform(-121.0, 46.5)
    xs, ys = x0 + np.arange(-300, 300) * 3000.0, y0 + np.arange(-200, 200) * 3000.0
    data = np.zeros((1, 1, len(ys), len(xs)), dtype=np.float32)
    return xr.Dataset(
        {"temperature_2m": (("init_time", "lead_time", "y", "x"), data)},
        coords={"x": xs, "y": ys, "spatial_ref": ((), 0, {"crs_wkt": CRS.from_proj4(LAMBERT).to_wkt()})},
    )


def test_grid_window_on_a_lat_lon_grid() -> None:
    dataset = lat_lon_dataset()
    window = grid_window(dataset, REGION, "temperature_2m")
    lats = dataset.latitude.values[window.rows]
    lons = dataset.longitude.values[window.cols]
    # the region plus two cells of margin each side
    assert (lats.max(), lats.min()) == (50.0, 43.0)
    assert (lons.min(), lons.max()) == (-127.0, -115.0)
    assert not window.flip
    assert window.transform @ (0, 0) == (-127.25, 50.25)


def test_grid_window_on_a_projected_grid_puts_north_up() -> None:
    window = grid_window(lambert_dataset(), REGION, "temperature_2m")
    assert window.flip and window.transform.e < 0
    to_lambert = Transformer.from_crs("EPSG:4326", LAMBERT, always_xy=True)
    left, top = window.transform @ (0, 0)
    right, bottom = window.transform @ (window.cols.stop - window.cols.start, window.rows.stop - window.rows.start)
    for lon, lat in [(REGION[0], REGION[1]), (REGION[2], REGION[3]), (REGION[0], REGION[3]), (REGION[2], REGION[1])]:
        x, y = to_lambert.transform(lon, lat)
        assert left < x < right and bottom < y < top


def test_grid_window_is_cut_to_the_grid_and_raises_outside_it() -> None:
    dataset = lat_lon_dataset()
    window = grid_window(dataset, (-140.0, 30.0, -100.0, 60.0), "temperature_2m")  # past every edge
    assert (window.rows, window.cols) == (slice(0, dataset.latitude.size), slice(0, dataset.longitude.size))
    with pytest.raises(ValueError, match="outside the grid"):
        grid_window(dataset, (10.0, 10.0, 20.0, 20.0), "temperature_2m")


# --- catalog


def test_store_url_reads_the_stac_collection() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://stac.dynamical.org/noaa-gfs-forecast-virtual/collection.json"
        return httpx.Response(200, json={"assets": {"icechunk-https": {"href": "https://bucket/gfs/v0.1.0.icechunk"}}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert store_url("noaa-gfs-forecast-virtual", client) == "https://bucket/gfs/v0.1.0.icechunk"


def test_virtual_chunk_buckets_are_pinned_to_aws(monkeypatch) -> None:
    """AWS_ENDPOINT_URL_S3 names our own bucket; upstream chunks must not be fetched from there."""
    import icechunk

    from upslope.archive.sources.catalog import pin_aws_endpoints

    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", "http://minio:9000")
    config = icechunk.RepositoryConfig.default()
    config.set_virtual_chunk_container(icechunk.VirtualChunkContainer("s3://noaa-gfs-bdp-pds/", icechunk.s3_store(region="us-east-1")))
    config.set_virtual_chunk_container(icechunk.VirtualChunkContainer("gs://ecmwf-open-data/", icechunk.gcs_store()))
    pin_aws_endpoints(config)
    s3 = config.get_virtual_chunk_container("s3://noaa-gfs-bdp-pds/").store
    assert s3[0].endpoint_url == "https://s3.us-east-1.amazonaws.com" and s3[0].region == "us-east-1"
    assert isinstance(config.get_virtual_chunk_container("gs://ecmwf-open-data/").store, icechunk.ObjectStoreConfig.Gcs)


def test_anonymous_credentials_by_bucket_kind() -> None:
    assert anonymous_credentials("s3://noaa-gfs-bdp-pds/") is not None
    assert anonymous_credentials("gs://ecmwf-open-data/") is not None
    with pytest.raises(ValueError):
        anonymous_credentials("az://somewhere/")
