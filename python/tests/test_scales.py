"""Color scales for gridded map layers."""

import numpy as np

from upslope.sync.scales import NODATA_INDEX, SCALES, conversion, convert, oklch


def test_unit_conversions_from_archive_units() -> None:
    np.testing.assert_allclose(convert(np.array([0.0, 100.0]), "degC", SCALES["temperature_f"]), [32.0, 212.0])
    np.testing.assert_allclose(convert(np.array([25.4]), "mm", SCALES["precip_in"]), [1.0])
    np.testing.assert_allclose(convert(np.array([0.0254]), "m", SCALES["snow_in"]), [1.0])
    np.testing.assert_allclose(convert(np.array([0.3048]), "m", SCALES["height_ft"]), [1.0])
    np.testing.assert_allclose(convert(np.array([1.0]), "m s-1", SCALES["wind_mph"]), [2.2369363])
    assert conversion("degC", "in") is None


def test_scale_colors_values() -> None:
    scale = SCALES["precip_in"]
    indices = scale.colorize(np.array([np.nan, 0.0, 0.01, 0.07, 10.0]))
    assert list(indices) == [NODATA_INDEX, NODATA_INDEX, 0, 1, len(scale.stops) - 1]
    temperature = SCALES["temperature_f"]
    # not see-through: values under the first stop get its color
    assert temperature.colorize(np.array([-40.0]))[0] == 0


def test_ramp_scales_match_the_design_palette_and_draw_continuous_legends() -> None:
    assert oklch(0.38, 0.14, 300) == "#4f2980" and oklch(0.88, 0.15, 105) == "#e6dd5a"  # the design's hex fallbacks
    temperature = SCALES["temperature_f"]
    assert dict(temperature.stops)[-20] == "#4f2980" and temperature.stops[-1] == (70, "#cb234a")
    assert temperature.stops[0][0] == -40  # past the design's -20, for the coldest snaps
    assert dict(temperature.stops)[32] == "#e6dd5a" and len(temperature.stops) == 56  # every 2 °F
    legend = temperature.legend()
    assert legend.continuous and legend.ticks == [-40, -30, -20, -10, 0, 10, 20, 32, 50, 60, 70]
    snow = SCALES["snow_in"].legend()
    assert not snow.continuous and snow.ticks is None and [stop.value for stop in snow.stops][-1] == 48
    # snow depth: the same colors over a deeper range
    depth = SCALES["snow_depth_in"]
    assert [color for _, color in depth.stops] == [color for _, color in SCALES["snow_in"].stops]
    assert depth.stops[-1][0] == 120
    assert SCALES["height_ft"].stops[-1][0] == 16000
