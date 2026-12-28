"""CLI for weather station observations: one check, or the loop that runs one every 15 minutes."""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import click

from upslope.cli.sync import config_option
from upslope.logging import configure_logging, get_logger

if TYPE_CHECKING:
    import httpx

    from upslope.config import StationsConfig
    from upslope.stations.loop import StationsLoop
    from upslope.stations.spec import StationsStatus

logger = get_logger(__name__)


def _stations_config(config_path: Path, network_ids: tuple[str, ...] = ()) -> "StationsConfig":
    from upslope.config import ForecastConfig

    stations = ForecastConfig.load(config_path).stations
    if stations is None:
        raise click.ClickException(f"{config_path.name} has no stations")
    if unknown := [n for n in network_ids if stations.network(n) is None]:
        raise click.ClickException(f"unknown network {', '.join(unknown)}; configured: {', '.join(n.id for n in stations.networks)}")
    return stations


def _loop(config: "StationsConfig", client: "httpx.AsyncClient", interval: timedelta) -> "StationsLoop":
    from upslope.clients.observations import ObservationStore
    from upslope.clients.storage import StorageClient
    from upslope.stations.loop import StationsLoop
    from upslope.stations.sources import build_source

    sources = {network.id: build_source(network, client) for network in config.networks}
    return StationsLoop(config=config, store=ObservationStore(StorageClient.build()), sources=sources, interval=interval)


@click.command()
@config_option
@click.option("-n", "--network", "network_ids", multiple=True, help="Only this network (repeatable). Defaults to all.")
@click.option(
    "--hours", type=click.IntRange(1, 24 * 31), help="Read this many hours back instead of each network's lookback (a backfill)."
)
@click.option("-v", "--verbose", is_flag=True, help="Log more detail.")
def stations(config_path: Path, network_ids: tuple[str, ...], hours: int | None, verbose: bool) -> None:
    """Read every network's (or those given with -n) new station observations once, to storage, then exit.

    The same check `stations-loop` runs on a schedule; it also updates observations/catalog.json and status.json.
    """
    from upslope.stations.sources import new_client

    configure_logging(verbose)
    config = _stations_config(config_path, network_ids)

    async def run() -> "StationsStatus":
        async with new_client() as client:
            loop = _loop(config, client, timedelta(minutes=15))
            return await loop.run_check(list(network_ids) or None, timedelta(hours=hours) if hours else None)

    status = asyncio.run(run())
    chosen = set(network_ids) or {n.id for n in config.networks}
    failed = []
    for network in status.networks:
        if network.id not in chosen:
            continue
        click.echo(f"{network.id}: {network.state} in {network.seconds:.0f}s, {network.stations} stations, {network.values} values")
        if network.error:
            click.echo(f"  error: {network.error}")
            failed.append(network.id)
    if failed:
        raise click.ClickException(f"stations check failed for {', '.join(failed)}")


@click.command("stations-loop")
@config_option
@click.option("--interval", type=click.IntRange(1, 1440), default=15, show_default=True, help="Minutes between checks, on the clock.")
@click.option("--run-immediately", is_flag=True, help="Also check once at startup, instead of waiting for the first slot.")
@click.option("-v", "--verbose", is_flag=True, help="Log more detail.")
def stations_loop(config_path: Path, interval: int, run_immediately: bool, verbose: bool) -> None:
    """Read every network's new station observations on a schedule, forever.

    The only writer of observations/ in the private bucket. In production it runs beside the sync on the sync
    machine, under `upslope loops`. Errors are logged and recorded in observations/status.json; they never stop it.
    """
    from upslope.stations.sources import new_client

    configure_logging(verbose)
    config = _stations_config(config_path)

    async def run() -> None:
        async with new_client() as client:
            await _loop(config, client, timedelta(minutes=interval)).run_forever(run_immediately=run_immediately)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("stations loop stopped")
