from pathlib import Path

import attrs
import pytest
import yaml

from upslope.cli import DEFAULT_CONFIG
from upslope.config import (
    ChunkShape,
    ConfigError,
    Defaults,
    DynamicalSourceConfig,
    ForecastConfig,
    HourRange,
    Layer,
    MapConfig,
    MapLayerConfig,
    Model,
    OpenMeteoSourceConfig,
    ShardShape,
    SourceField,
    TerrainConfig,
    UwWrfSourceConfig,
    ValueQuantization,
    Variable,
)

REGION = (-126.0, 44.0, -116.0, 49.0)
TEMPERATURE = Variable("temperature_2m", "Temperature", "degC", ValueQuantization(0.05, -80, 60))
PRECIPITATION = Variable("precipitation", "Precipitation", "mm", ValueQuantization(0.01, 0, 300), kind="sum")
SURFACE_TEMP = Layer("surface-temp", "Surface temperature", "Temperature", ("temperature_2m",), scale="temperature_f",
                     values=ValueQuantization(0.1, -80, 140))
PRECIP_3H = Layer("3-hour-precip", "3-hour precipitation", "Precipitation", ("precipitation",), "sum", 3, "precip_in",
                  ValueQuantization(0.001, 0, 20))
LONGWAVE = Layer("longwave", "Outgoing longwave radiation", "Clouds")


def gridded(map_layers: list | None = None, leads: list[HourRange] | None = None, **kwargs) -> Model:
    return Model(
        id=kwargs.pop("id", "test"),
        name="Test",
        source=DynamicalSourceConfig("test-dataset"),
        start_times=[0, 6, 12, 18],
        keep_runs=4,
        region=REGION,
        leads=leads or [HourRange(last=12, step=1)],
        variables={"temperature_2m": SourceField(("t2m",)), "precipitation": SourceField(("tp",), "run_total")},
        map=MapConfig([MapLayerConfig(layer) if isinstance(layer, str) else layer for layer in map_layers]) if map_layers else None,
        **kwargs,
    )


def uw(*layers: MapLayerConfig) -> Model:
    return Model("uw", "UW", UwWrfSourceConfig(), [0, 12], 14, map=MapConfig(list(layers)))


def config(*models: Model, layers: list[Layer] | None = None, default_model: str | None = None) -> ForecastConfig:
    return ForecastConfig(
        Defaults(REGION, chunks=ChunkShape(2, 4, 4), shards=ShardShape(8, 8)),
        [TEMPERATURE, PRECIPITATION],
        layers if layers is not None else [SURFACE_TEMP, PRECIP_3H, LONGWAVE],
        list(models),
        default_model,
    )


def test_repo_config_loads() -> None:
    loaded = ForecastConfig.load(DEFAULT_CONFIG)
    assert {m.id for m in loaded.gridded_models} == {"hrrr_3km", "rrfs_3km", "gfs_0.25", "aifs_0.25", "hrdps_2.5km", "ifs_0.25", "nbm_2.5km"}
    assert [m.id for m in loaded.map_models][:2] == ["uwwrf_4km", "uwwrf_1.33km"]
    assert loaded.model("hrrr_3km").name == "HRRR"  # one name, as point forecasts show it
    gfs = loaded.model("gfs_0.25")
    assert len(gfs.lead_hours) == 209 and gfs.lead_hours[120:122] == [120, 123]
    assert gfs.region == (-154, 35, -104, 64) and gfs.keep_runs == 8  # from the defaults: western North America
    chunks, shards = loaded.chunking(gfs)
    assert (chunks.leads, chunks.rows, shards.cols) == (24, 64, 512)  # a per-model override over the defaults
    assert isinstance(loaded.model("ifs_0.25").source, OpenMeteoSourceConfig)
    # IFS's 3-hourly lead times end at 144; NBM's 3-hour amounts end at 36, then 6-hour ones run to 264
    ifs = {layer.id: layer for layer in loaded.map_layers(loaded.model("ifs_0.25"))}
    assert ifs["3-hour-precip"].hours[-1] == 144 and ifs["6-hour-precip"].hours[-1] == 360
    nbm = {layer.id: layer for layer in loaded.map_layers(loaded.model("nbm_2.5km"))}
    assert nbm["3-hour-precip"].hours[-1] == 36 and nbm["6-hour-precip"].hours[-2:] == [258, 264]
    # the map's 3-hour precipitation starts at hour 3; GFS draws every 3 hours to 240
    precip = next(layer for layer in loaded.map_layers(gfs) if layer.id == "3-hour-precip")
    assert precip.hours[:2] == [3, 6] and precip.hours[-1] == 240
    hrdps = {layer.id: layer for layer in loaded.map_layers(loaded.model("hrdps_2.5km"))}
    assert hrdps["cloud-cover"].hours[0] == 1 and hrdps["surface-temp"].hours[0] == 0
    assert loaded.maptypes == {"washington", "pacific-northwest", "western-washington", "pacific-northwest-hr"}
    # the default draws every layer but the image-only ones and 6-hour precipitation (for models with 6-hourly steps)
    assert loaded.default_model == "rrfs_3km"
    drawn = {layer.id for layer in loaded.map_layers(loaded.model("rrfs_3km"))}
    assert {layer.id for layer in loaded.layers} - drawn == {"6-hour-precip", "model-snow", "integrated-cloud", "longwave"}
    assert loaded.domain == loaded.defaults.region  # every gridded model takes the default
    # the map's layer rail: a button per group, and a short label for each of its layers
    assert all(layer.group and layer.short for layer in loaded.layers)
    assert getattr(loaded.layer("freezing-level"), "group", None) == "Temperature"


def test_map_layers_resolve_hours_and_fingerprints() -> None:
    base = config(gridded(["surface-temp", "3-hour-precip"]))
    temp, precip = base.map_layers(base.models[0])
    assert temp.hours == list(range(13)) and precip.hours == list(range(3, 13))
    assert temp.name == "Surface temperature" and temp.layer is SURFACE_TEMP
    # the archive is part of what's drawn: archiving differently draws again
    rechunked = config(gridded(["surface-temp", "3-hour-precip"], chunks=ChunkShape(leads=4)))
    assert rechunked.map_layers(rechunked.models[0])[0].fingerprint != temp.fingerprint
    # 6-hourly leads can't give a 3-hour sum
    with pytest.raises(ConfigError, match="can't be drawn at any"):
        config(gridded(["3-hour-precip"], leads=[HourRange(last=12, step=6)]))
    with pytest.raises(ConfigError, match=r"can't be drawn at hours \[0\]"):
        config(gridded([MapLayerConfig("3-hour-precip", hours=HourRange(last=6))]))
    # a model's hours are filtered to what each layer can draw
    every3 = config(attrs.evolve(gridded(), map=MapConfig([MapLayerConfig("surface-temp"), MapLayerConfig("3-hour-precip")], HourRange(last=12, step=3))))
    assert [layer.hours for layer in every3.map_layers(every3.models[0])] == [[0, 3, 6, 9, 12], [3, 6, 9, 12]]


def test_config_rejects_bad_maps() -> None:
    with pytest.raises(ConfigError, match="isn't one of the layers"):
        config(gridded(["snow"]))
    with pytest.raises(ConfigError, match="image-only layer"):
        config(gridded(["longwave"]))
    with pytest.raises(ConfigError, match="doesn't archive"):
        config(Model("x", "X", DynamicalSourceConfig("d"), [0], 1, region=REGION, leads=[HourRange(last=6)],
                     variables={"precipitation": SourceField(("tp",), "run_total")}, map=MapConfig([MapLayerConfig("surface-temp")])))
    with pytest.raises(ConfigError, match="only UW WRF layers"):
        config(gridded([MapLayerConfig("surface-temp", url="https://x/{init}/{hour}", maptype="m")]))
    with pytest.raises(ConfigError, match="needs a url, hours and maptype"):
        config(uw(MapLayerConfig("longwave")))
    with pytest.raises(ConfigError, match="url must use exactly"):
        config(uw(MapLayerConfig("longwave", HourRange(last=6), "https://x/{hour}", "pnw")))
    with pytest.raises(ConfigError, match="isn't a model on the map"):
        config(gridded(), default_model="test")
    with pytest.raises(ConfigError, match="needs a sum variable"):
        config(gridded(), layers=[Layer("x", "X", variables=("temperature_2m",), derive="sum", hours=3, scale="precip_in",
                                        values=ValueQuantization(0.01, 0, 10))])
    with pytest.raises(ConfigError, match="can't show"):
        config(gridded(), layers=[Layer("x", "X", variables=("temperature_2m",), scale="precip_in", values=ValueQuantization(0.01, 0, 10))])
    with pytest.raises(ConfigError, match="only layers drawn"):
        Layer("x", "X", scale="precip_in")
    with pytest.raises(ConfigError, match="needs `values`"):
        Layer("x", "X", variables=("temperature_2m",), scale="temperature_f")


def test_config_rejects_bad_models() -> None:
    with pytest.raises(ConfigError, match="isn't one of the variables"):
        config(Model("x", "X", DynamicalSourceConfig("d"), [0], 1, region=REGION, leads=[HourRange(last=6)],
                     variables={"snow_depth": SourceField(("snow",))}))
    with pytest.raises(ConfigError, match="whole chunks"):
        config(gridded(shards=ShardShape(rows=6)))
    with pytest.raises(ConfigError, match="gives a sum"):
        config(Model("x", "X", DynamicalSourceConfig("d"), [0], 1, region=REGION, leads=[HourRange(last=6)],
                     variables={"temperature_2m": SourceField(("t",), "run_total")}))
    with pytest.raises(ConfigError, match="takes 2 field"):
        SourceField(("u",), "grid_wind_u")
    with pytest.raises(ConfigError, match="increasing"):
        gridded(leads=[HourRange(last=6), HourRange(first=3, last=9)])
    with pytest.raises(ConfigError, match="archives nothing"):
        Model("uw", "UW", UwWrfSourceConfig(), [0], 1, region=REGION, map=MapConfig([]))
    with pytest.raises(ConfigError, match="needs a map"):
        Model("uw", "UW", UwWrfSourceConfig(), [0], 1)
    with pytest.raises(ConfigError, match="needs a region"):
        Model("x", "X", DynamicalSourceConfig("d"), [0], 1, leads=[HourRange(last=6)], variables={"temperature_2m": SourceField(("t",))})
    for wrong in (TerrainConfig, lambda: TerrainConfig(field="h", openmeteo="d")):
        with pytest.raises(ConfigError, match="one of field or openmeteo"):
            wrong()


def test_archive_fingerprint_follows_what_is_stored() -> None:
    base = config(gridded())
    model = base.models[0]
    assert base.archive_fingerprint(model) == config(gridded()).archive_fingerprint(gridded())
    rechunked = gridded(chunks=ChunkShape(leads=4))
    assert config(rechunked).archive_fingerprint(rechunked) != base.archive_fingerprint(model)
    # adding terrain archives runs again, which is how existing runs gain it
    with_terrain = gridded(terrain=TerrainConfig(field="geopotential_height_surface"))
    assert config(with_terrain).archive_fingerprint(with_terrain) != base.archive_fingerprint(model)
    # the map isn't part of what's archived
    mapped = gridded(["surface-temp"])
    assert config(mapped).archive_fingerprint(mapped) == base.archive_fingerprint(model)


def test_load_reads_shorthand_and_defaults(tmp_path: Path) -> None:
    path = tmp_path / "forecast.yaml"
    data = {
        "defaults": {"region": [-126, 44, -116, 49], "keep_runs": 3},
        "variables": {"temperature_2m": {"name": "t", "units": "degC", "values": {"step": 0.1, "min": -80, "max": 60}}},
        "layers": {
            "surface-temp": {"name": "Surface temperature", "from": "temperature_2m", "scale": "temperature_f",
                             "values": {"step": 0.1, "min": -80, "max": 140}},
            "longwave": {"name": "Longwave"},
        },
        "default_model": "m",
        "models": [
            {"id": "m", "name": "M", "source": {"kind": "openmeteo", "domain": "d"}, "leads": [{"last": 6}],
             "variables": {"temperature_2m": "temperature_2m"}, "map": {"layers": ["surface-temp"]}},
            {"id": "uw", "name": "UW", "source": {"kind": "uw_wrf"}, "start_times": [0, 12],
             "map": {"layers": [{"id": "longwave", "url": "https://x/{init:%Y%m%d%H}/{hour:02d}.gif", "hours": {"last": 6}, "maptype": "pnw"}]}},
        ],
    }
    path.write_text(yaml.safe_dump(data))
    loaded = ForecastConfig.load(path)
    m, uw_model = loaded.models
    assert m.variables["temperature_2m"] == SourceField(("temperature_2m",))
    assert m.region == (-126, 44, -116, 49) and m.keep_runs == 3 and m.start_times == [0, 6, 12, 18]
    assert uw_model.region is None and uw_model.start_times == [0, 12]
    assert loaded.layer("surface-temp").variables == ("temperature_2m",)
    assert loaded.map_layers(uw_model)[0].maptype == "pnw" and loaded.map_layers(uw_model)[0].hours == [0, 3, 6]
    data["variables"]["temperature_2m"]["units"] = "furlongs"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError, match="unknown units"):
        ForecastConfig.load(path)
