"""CLI for the sync: one check, or the loop that runs one every 15 minutes."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import click

from upslope.cli import DEFAULT_CONFIG
from upslope.logging import configure_logging, get_logger

if TYPE_CHECKING:
    from concurrent.futures import Executor

    from upslope.config import ForecastConfig
    from upslope.sync.driver import SyncDriver

logger = get_logger(__name__)

config_option = click.option(
    "-c", "--config", "config_path", type=click.Path(path_type=Path), default=DEFAULT_CONFIG, help="Config file."
)
workers_option = click.option(
    "--workers", type=click.IntRange(1, 64), help="Worker processes for archiving and drawing. Defaults to one per CPU."
)


def _load(config_path: Path, model_ids: tuple[str, ...] = ()) -> "ForecastConfig":
    from upslope.config import ForecastConfig

    config = ForecastConfig.load(config_path)
    if unknown := [model_id for model_id in model_ids if config.model(model_id) is None]:
        raise click.ClickException(f"unknown model {', '.join(unknown)}; configured: {', '.join(m.id for m in config.models)}")
    return config


def _driver(config: "ForecastConfig", executor: "Executor") -> "SyncDriver":
    from upslope.clients.storage import StorageClient
    from upslope.sync.loop import build_driver

    return build_driver(config, StorageClient.build(), StorageClient.build_public(), executor)


@click.command()
@config_option
@click.option("-m", "--model", "model_ids", multiple=True, help="Only this model (repeatable). Defaults to every model.")
@click.option("-f", "--force", is_flag=True, help="Archive and draw each model's newest run again, even if it's up to date.")
@workers_option
@click.option("-v", "--verbose", is_flag=True, help="Log per-field detail.")
def sync(config_path: Path, model_ids: tuple[str, ...], force: bool, workers: int | None, verbose: bool) -> None:
    """Sync every model (or those given with -m) once, to storage, then exit.

    The same check `sync-loop` runs on a schedule, without recording it in forecasts/status.json: archive each
    model's new complete runs, and draw its newest run's map.
    """
    from upslope.sync.workers import start_pool

    configure_logging(verbose)
    config = _load(config_path, model_ids)
    driver = _driver(config, start_pool(workers))
    driver.new_executor = lambda: start_pool(workers)
    driver.model_timeout = None
    try:
        statuses = asyncio.run(driver.run(list(model_ids) or None, force=force))
    finally:
        driver.executor.shutdown()
    for status in statuses:
        drawn = f"; drew {status.drawn} ({status.frames} frames)" if status.drawn else ""
        click.echo(f"{status.id}: {status.state} in {status.seconds:.0f}s, archived {', '.join(status.archived) or 'nothing'}{drawn}")
        for warning in status.warnings:
            click.echo(f"  warning: {warning}")
        if status.error:
            click.echo(f"  error: {status.error}")
    if failed := [status.id for status in statuses if status.state == "failed"]:
        raise click.ClickException(f"sync failed for {', '.join(failed)}")


@click.command()
@config_option
@click.option("--interval", type=click.IntRange(1, 1440), default=15, show_default=True, help="Minutes between checks, on the clock.")
@click.option("--run-immediately", is_flag=True, help="Also check once at startup, instead of waiting for the first slot.")
@workers_option
@click.option("-v", "--verbose", is_flag=True, help="Log per-field detail.")
def sync_loop(config_path: Path, interval: int, run_immediately: bool, workers: int | None, verbose: bool) -> None:
    """Run the sync: archive new runs of every model and draw their maps on a schedule, forever.

    Runs as its own process (in production, the `sync` Fly process group), the only writer of archive/ in the
    private bucket and forecasts/ in the public one. Each check's outcome is written to forecasts/status.json, which
    /fx/status reports. Errors are logged and recorded; they never stop the loop.
    """
    from datetime import timedelta

    from upslope.sync.loop import SyncLoop
    from upslope.sync.workers import start_pool

    configure_logging(verbose)
    # fail fast (and let the machine restart) on a broken config or missing credentials
    config = _load(config_path)
    driver = _driver(config, start_pool(workers))
    # a worker killed (for running out of memory, say) breaks its pool: the driver starts another
    driver.new_executor = lambda: start_pool(workers)
    loop = SyncLoop(driver, interval=timedelta(minutes=interval))
    try:
        asyncio.run(loop.run_forever(run_immediately=run_immediately))
    except KeyboardInterrupt:
        logger.info("sync stopped")
    finally:
        driver.executor.shutdown(wait=False, cancel_futures=True)
