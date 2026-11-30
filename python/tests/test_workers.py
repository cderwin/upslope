"""The sync's worker processes: what they're given must cross a process boundary."""

import pickle
from pathlib import Path

from affine import Affine

from tests.test_sync import gif
from upslope.cli import DEFAULT_CONFIG
from upslope.config import ForecastConfig
from upslope.models.uw_wrf.georegistration import WRF_LAMBERT_CRS
from upslope.sync.frames import draw_image
from upslope.sync.workers import start_pool


def test_the_config_and_its_map_layers_pickle() -> None:
    config = ForecastConfig.load(DEFAULT_CONFIG)
    copy = pickle.loads(pickle.dumps(config))
    hrrr = copy.model("hrrr_3km")
    assert copy.map_layers(hrrr) == config.map_layers(config.model("hrrr_3km"))


def test_a_spawned_worker_draws_an_image(tmp_path: Path) -> None:
    image = tmp_path / "frame.gif"
    image.write_bytes(gif(1))
    transform = Affine(4000.0, 0, -600_000.0, 0, -4000.0, 1_000_000.0)
    with start_pool(1) as pool:
        tiles, extent = pool.submit(draw_image, image, WRF_LAMBERT_CRS, transform, tmp_path / "frame.pmtiles", "test").result(timeout=120)
    assert (tmp_path / "frame.pmtiles").read_bytes()[:7] == b"PMTiles"
    assert tiles.maxzoom >= tiles.minzoom == 0 and len(extent) == 64
