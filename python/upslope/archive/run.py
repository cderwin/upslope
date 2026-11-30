"""Archiving one run: read each standard variable's upstream fields, standardize it (`conversions.standardize`)
and write it to a local Zarr store one variable at a time, with the model's terrain (`archive/terrain.py`). A run
whose terrain can't be had is archived without it. Which runs to archive, and uploading them, is the sync's job
(`upslope.sync.driver`).
"""

from datetime import UTC, datetime
from pathlib import Path

from attrs import define

from upslope.config import ForecastConfig, Model
from upslope.archive.conversions import MissingField, standardize
from upslope.archive.sources.base import ArchiveSource
from upslope.archive.store import ArchivedRun, run_key
from upslope.archive.terrain import StaticHeights, model_terrain
from upslope.archive.writer import RunWriter
from upslope.logging import get_logger

logger = get_logger(__name__)

@define
class RunResult:
    """What archiving one run produced.

    Attributes:
        run: The archived run, as the index lists it.
        missing: Standard variables left out because the upstream doesn't publish their fields.
        dropped: Variable -> upstream lead times left out because they aren't on the model's lead-time axis.
        bytes: Size of the stored run.
        terrain_problem: Why the run has no terrain, if the model has one configured but it couldn't be stored.
    """

    run: ArchivedRun
    missing: list[str]
    dropped: dict[str, list[float]]
    bytes: int
    terrain_problem: str | None = None


def archive_run(
    config: ForecastConfig,
    model: Model,
    source: ArchiveSource,
    initialized: datetime,
    folder: Path,
    now: datetime,
    heights: StaticHeights | None = None,
) -> tuple[RunResult, Path]:
    """Read and standardize one run into a local store (blocking).

    Args:
        config: The config.
        model: The model.
        source: Its source.
        initialized: When the run started.
        folder: Folder to write the store in.
        now: When it's archived.
        heights: Open-Meteo's static heights, for models whose terrain comes from there.

    Returns:
        The result (its size not yet known) and the store's folder. Raises MissingField if the source has none of
        the variables, ValueError if a variable doesn't fit its config.
    """
    reader = source.open_run(model, initialized)
    writer: RunWriter | None = None
    written: list[str] = []
    missing: list[str] = []
    dropped: dict[str, list[float]] = {}
    path = folder / run_key(initialized)
    chunks, shards = config.chunking(model)
    try:
        for variable_id, source_field in model.variables.items():
            variable = config.variable(variable_id)
            try:
                fields = [reader.read(name) for name in source_field.fields]
            except MissingField as e:
                logger.warning("%s left out: %s", variable_id, e)
                missing.append(variable_id)
                continue
            try:
                values, left_out = standardize(variable, source_field, fields, reader.grid, model.lead_hours)
            except ValueError as e:
                raise ValueError(f"{variable_id}: {e}") from e
            if left_out:
                dropped[variable_id] = left_out
            if writer is None:
                attributes = {
                    "model": model.id,
                    "source": model.source.describe(),
                    "fingerprint": config.archive_fingerprint(model),
                    "archived_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                }
                if model.attribution:
                    attributes["attribution"] = model.attribution
                writer = RunWriter(path, reader.grid, model.lead_hours, chunks, shards, initialized, attributes)
            writer.write(variable, values, source_field.describe())
            written.append(variable_id)
        if writer is None:
            raise MissingField(f"{model.source.describe()} has none of {model.id}'s variables")
        terrain_problem = None
        if model.terrain is not None:
            try:
                terrain, terrain_source = model_terrain(model, reader, heights)
                writer.write_terrain(terrain, terrain_source)
            except (MissingField, ValueError) as e:
                # the forecast is still worth keeping; point forecasts just can't adjust it to an elevation
                logger.warning("terrain left out: %s", e)
                terrain_problem = str(e)
        writer.finish()
    finally:
        reader.close()
    run = ArchivedRun(initialized, config.archive_fingerprint(model), now, written)
    return RunResult(run, missing, dropped, 0, terrain_problem), path
