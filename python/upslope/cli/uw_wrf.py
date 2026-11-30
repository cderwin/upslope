from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import click
from cattrs.preconf.json import make_converter

from upslope.cli import DEFAULT_CONFIG, load_annotations

if TYPE_CHECKING:
    from upslope.config import ForecastConfig, Model
    from upslope.models.uw_wrf.image_client import ImageClient

config_option = click.option(
    "-c", "--config", "config_path", type=click.Path(path_type=Path), default=DEFAULT_CONFIG,
    help="Config file.",
)
model_option = click.option("-m", "--model", "model_ids", multiple=True, help="Only this model (repeatable).")
run_option = click.option(
    "--run",
    type=click.DateTime(["%Y%m%d%H", "%Y-%m-%dT%H", "%Y-%m-%dT%HZ"]),
    help="Run initialization time in UTC, e.g. 2026102900 or 2026-10-29T00Z. Defaults to the newest complete run.",
)


def _select_models(config: "ForecastConfig", model_ids: tuple[str, ...]) -> list["Model"]:
    """The UW WRF models given (or all of them)."""
    uw = [model for model in config.models if not model.gridded]
    if unknown := [model_id for model_id in model_ids if model_id not in {m.id for m in uw}]:
        raise click.ClickException(f"unknown model {', '.join(unknown)}; UW WRF models: {', '.join(m.id for m in uw)}")
    return [model for model in uw if not model_ids or model.id in model_ids]


async def _resolve_run(client: "ImageClient", config: "ForecastConfig", model: "Model", run: datetime | None) -> datetime:
    """The run to use: the one given, else the newest complete run, else the newest run."""
    if run is not None:
        return run.replace(tzinfo=UTC)
    initialized = await client.latest_complete_run(model, config.map_layers(model))
    if initialized is not None:
        return initialized
    newest = model.initializations(datetime.now(UTC))[0]
    click.echo(f"{model.id} has no complete run; checking the newest run")
    return newest


@click.command()
@config_option
@model_option
@run_option
def check_layers(config_path: Path, model_ids: tuple[str, ...], run: datetime | None) -> None:
    """Check that every hour of every UW WRF layer exists upstream, e.g. after editing the config.

    Checks the newest complete run unless --run is given. Exits with an error if any layer has a problem.
    Gridded models are checked against their sources with `upslope archive-check`.
    """
    import asyncio

    import httpx

    from upslope.config import ForecastConfig
    from upslope.models.uw_wrf.image_client import ImageClient, Throttle

    config = ForecastConfig.load(config_path)

    async def uw_results(model: "Model") -> tuple[datetime, dict]:
        # a one-off sweep of a few hundred HEADs: a little faster than the sync's pace, still throttled
        client = ImageClient(throttle=Throttle(concurrency=4, interval=0.1))
        initialized = await _resolve_run(client, config, model, run)

        async def check(layer, hour) -> str:
            try:
                return "ok" if await client.image_exists(layer, initialized, hour) else "missing"
            except httpx.HTTPError as e:
                return f"error ({e.__class__.__name__})"

        checks = [(layer, hour) for layer in config.map_layers(model) for hour in layer.hours]
        return initialized, dict(zip(checks, await asyncio.gather(*(check(*c) for c in checks))))

    problems = 0
    for model in _select_models(config, model_ids):
        initialized, results = asyncio.run(uw_results(model))
        click.echo(f"{model.id} run {initialized:%Y-%m-%d %HZ}:")
        for layer in config.map_layers(model):
            bad = {hour: results[(layer, hour)] for hour in layer.hours if results[(layer, hour)] != "ok"}
            if not bad:
                click.echo(f"  ok       {layer.id}: {len(layer.hours)} hours")
                continue
            problems += 1
            details = ", ".join(f"{hour} {status}" for hour, status in bad.items())
            click.echo(f"  PROBLEM  {layer.id}: {details}")
            click.echo(f"           e.g. {layer.image_url(initialized, next(iter(bad)))}")
    if problems:
        raise click.ClickException(f"{problems} layer(s) have problems")


@click.command()
@click.option(
    "--snapshot",
    type=click.Path(path_type=Path, file_okay=False, exists=True),
    help="Read annotations from a snapshot directory (e.g. dev/georegistration) instead of storage.",
)
@click.option("--draft", is_flag=True, help="Check the draft in storage instead of the published annotations.")
def registration_error(snapshot: Path | None, draft: bool) -> None:
    """Print each maptype's fit error, in meters, as JSON."""
    from upslope.models.uw_wrf.georegistration import fit_report

    report = fit_report(load_annotations(snapshot, draft))
    click.echo(make_converter().dumps(report, indent=2))
