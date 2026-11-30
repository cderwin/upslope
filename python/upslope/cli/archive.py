"""CLI for the forecast archive: checking a model against its source, and building the elevation model."""

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import click

from upslope.cli import DEFAULT_CONFIG
from upslope.logging import configure_logging, get_logger

if TYPE_CHECKING:
    from upslope.archive.sources.base import ArchiveSource
    from upslope.config import ForecastConfig, Model

logger = get_logger(__name__)

RUN_FORMATS = ["%Y%m%d%H", "%Y-%m-%dT%H", "%Y-%m-%dT%HZ"]
config_option = click.option(
    "-c", "--config", "config_path", type=click.Path(path_type=Path), default=DEFAULT_CONFIG, help="Config file."
)
run_option = click.option("--run", type=click.DateTime(RUN_FORMATS), help="Run initialization time in UTC. Defaults to the newest complete run.")


def load_config(config_path: Path, model_ids: tuple[str, ...] = ()) -> "ForecastConfig":
    """Load the config; raises ClickException for a model id that isn't a gridded model."""
    from upslope.config import ForecastConfig

    config = ForecastConfig.load(config_path)
    gridded = [model.id for model in config.gridded_models]
    if unknown := [model_id for model_id in model_ids if model_id not in gridded]:
        raise click.ClickException(f"unknown model {', '.join(unknown)}; gridded models: {', '.join(gridded)}")
    return config


def resolve_run(source: "ArchiveSource", model: "Model", run: datetime | None) -> datetime:
    """The run given, else the newest complete one. Raises ClickException if none is complete."""
    if run is not None:
        return run.replace(tzinfo=UTC)
    for initialized in model.initializations(datetime.now(UTC)):
        if source.is_complete(model, initialized):
            return initialized
    raise click.ClickException(f"{model.id} has no complete run in the last {model.lookback_hours} hours")


@click.command()
@config_option
@click.option("-m", "--model", "model_id", required=True, help="Model id.")
@run_option
@click.option("-o", "--output", type=click.Path(path_type=Path, file_okay=False), help="Also write the run's store to this folder.")
@click.option("-v", "--verbose", is_flag=True, help="Log per-field detail.")
def archive_check(config_path: Path, model_id: str, run: datetime | None, output: Path | None, verbose: bool) -> None:
    """Check a model's config against its live source: read and standardize every variable of a run.

    Reports each variable's upstream fields that are missing, units that don't convert, lead times that don't fit
    the model's lead axis, and the range of its values (a quick check of units and conversions), then the same for
    the model's terrain. Nothing is written to storage; with --output, the run's store is written to a local folder.
    """
    import tempfile

    import numpy as np

    from upslope.archive.conversions import MissingField, standardize
    from upslope.sync.sources import build_sources
    from upslope.archive.sources.openmeteo import OpenMeteoRunSource
    from upslope.archive.terrain import model_terrain
    from upslope.archive.writer import RunWriter

    configure_logging(verbose)
    config = load_config(config_path, (model_id,))
    model = config.model(model_id)
    assert model is not None
    sources = build_sources()
    source = sources[model.source.kind]
    heights = sources["openmeteo"] if isinstance(sources["openmeteo"], OpenMeteoRunSource) else None
    initialized = resolve_run(source, model, run)
    click.echo(f"{model.id} ({model.source.describe()}) run {initialized:%Y-%m-%d %HZ}, {len(model.lead_hours)} lead times:")
    problems = 0
    chunks, shards = config.chunking(model)
    folder = output or Path(tempfile.mkdtemp(prefix="upslope-check-"))
    reader = source.open_run(model, initialized)
    writer = None
    try:
        for variable_id, source_field in model.variables.items():
            variable = config.variable(variable_id)
            try:
                fields = [reader.read(name) for name in source_field.fields]
                values, dropped = standardize(variable, source_field, fields, reader.grid, model.lead_hours)
            except (MissingField, ValueError) as e:
                problems += 1
                click.echo(f"  PROBLEM  {variable_id} <- {source_field.describe()}: {e}")
                continue
            with_data = int(np.isfinite(values).reshape(len(model.lead_hours), -1).any(axis=1).sum())
            finite = values[np.isfinite(values)]
            summary = f"{finite.min():.2f} to {finite.max():.2f} (mean {finite.mean():.2f}) {variable.units}" if finite.size else "no data"
            line = f"{variable_id} <- {source_field.describe()} [{fields[0].units}]: {with_data}/{len(model.lead_hours)} leads, {summary}"
            if dropped:
                problems += 1
                click.echo(f"  PROBLEM  {line}; upstream lead times {dropped} aren't on the lead axis")
            else:
                click.echo(f"  ok       {line}")
            if output is not None:
                writer = writer or RunWriter(folder / f"{initialized:%Y%m%dT%H}.zarr", reader.grid, model.lead_hours, chunks, shards, initialized, {"model": model.id})
                writer.write(variable, values, source_field.describe())
        if model.terrain is not None:
            try:
                terrain, terrain_source = model_terrain(model, reader, heights)
                finite = terrain[np.isfinite(terrain)]
                summary = f"{finite.min():.0f} to {finite.max():.0f} m" if finite.size else "no data"
                click.echo(f"  ok       terrain <- {terrain_source}: {summary}, {finite.size}/{terrain.size} cells")
                if writer is not None:
                    writer.write_terrain(terrain, terrain_source)
            except (MissingField, ValueError) as e:
                problems += 1
                click.echo(f"  PROBLEM  terrain <- {model.terrain.describe()}: {e}")
        if writer is not None:
            writer.finish()
            click.echo(f"wrote {folder / f'{initialized:%Y%m%dT%H}.zarr'}")
        grid = reader.grid
        click.echo(f"grid: {grid.shape[0]} x {grid.shape[1]} cells, transform {grid.geo_transform}")
    finally:
        reader.close()
        for each in sources.values():
            each.end_check()
    if problems:
        raise click.ClickException(f"{problems} problem(s)")


@click.command()
@config_option
@click.option("--bounds", type=float, nargs=4, metavar="W S E N",
              help="Area in degrees. Defaults to the area every archived model's region fits in.")
@click.option("-o", "--output", type=click.Path(path_type=Path, file_okay=False),
              help="Write the build to this folder instead of publishing it to storage (resumes a build there).")
@click.option("--work", type=click.Path(path_type=Path, file_okay=False),
              help="Build in this folder, resuming a build of the same area there, and publish from it. Defaults to a "
                   "temporary folder (a failed build then starts over).")
@click.option("--concurrency", type=click.IntRange(1, 16), default=4, show_default=True, help="Tiles built at once.")
@click.option("-v", "--verbose", is_flag=True, help="Log each tile.")
def archive_dem(config_path: Path, bounds: tuple[float, float, float, float] | None, output: Path | None,
                work: Path | None, concurrency: int, verbose: bool) -> None:
    """Build the elevation model point forecasts use and publish it to archive/dem/ in the private bucket.

    USGS 3DEP 1 arc-second, with Copernicus GLO-30 where 3DEP has no data, on one 1 arc-second grid (see
    upslope/archive/dem.py). Tiles are downloaded from their public buckets, tens of GB for a large area, so give
    --work to keep a build that stops part way: running again with the same folder resumes it. Once uploaded, the
    build becomes the current one, older builds are deleted, and so is the work folder's copy. With --output,
    nothing is written to storage.
    """
    import shutil
    import tempfile

    from upslope.archive.dem import DemBuilder, DemGrid, progress_path
    from upslope.archive.store import DEM_BUILD_FORMAT, ArchiveStore, DemIndex
    from upslope.clients.storage import StorageClient

    configure_logging(verbose)
    if output is not None and work is not None:
        raise click.ClickException("give --output or --work, not both")
    if bounds is None:
        regions = [model.region for model in load_config(config_path).gridded_models if model.region is not None]
        bounds = (min(r[0] for r in regions), min(r[1] for r in regions), max(r[2] for r in regions), max(r[3] for r in regions))
    try:
        grid = DemGrid(bounds)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    # fail on missing credentials before hours of downloading
    store = None if output is not None else ArchiveStore(StorageClient.build())
    built_at = datetime.now(UTC)
    build = f"{built_at:{DEM_BUILD_FORMAT}}.zarr"
    folder = output or work or Path(tempfile.mkdtemp(prefix="upslope-dem-"))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "dem.zarr"
    rows, cols = grid.shape
    click.echo(f"building {rows} x {cols} cells over {bounds} from {len(grid.tiles())} tiles in {path}")
    published = False
    try:
        summary = DemBuilder(grid, concurrency=concurrency).build(path, resume=output is not None or work is not None)
        size = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
        click.echo(f"cells: {summary.cells['3dep']} 3DEP, {summary.cells['glo30']} GLO-30, {summary.cells['none']} empty; "
                   f"{size / 1e6:.0f} MB")
        if summary.empty_tiles:
            click.echo(f"tiles with no data: {len(summary.empty_tiles)} (the sea, or outside both sources)")
        if store is None:
            click.echo(f"wrote {path}")
            return
        uploaded = store.publish_dem(path, DemIndex(build, built_at, list(bounds), summary.cells))
        published = True
        click.echo(f"published archive/dem/{build} ({uploaded / 1e6:.0f} MB)")
    finally:
        # a temporary folder always goes; a work folder only once its build is published
        if work is None and output is None:
            shutil.rmtree(folder, ignore_errors=True)
        elif published:
            shutil.rmtree(path, ignore_errors=True)
            progress_path(path).unlink(missing_ok=True)
