"""CLI for the sync machine: run the model sync and the stations loop side by side, as separate processes."""

import asyncio
import signal
import sys
from pathlib import Path

import click

from upslope.cli.sync import config_option, workers_option
from upslope.logging import configure_logging

LOOPS = ("sync", "stations")


def child_argv(name: str, config_path: Path, run_immediately: bool, workers: int | None, verbose: bool) -> list[str]:
    """The command that runs one loop: `upslope <name>-loop ...`, with this interpreter."""
    argv = [sys.executable, "-m", "upslope.cli.main", f"{name}-loop", "--config", str(config_path)]
    if run_immediately:
        argv.append("--run-immediately")
    if workers is not None and name == "sync":
        argv += ["--workers", str(workers)]
    if verbose:
        argv.append("--verbose")
    return argv


@click.command()
@config_option
@click.option(
    "--only", type=click.Choice(LOOPS), multiple=True, help="Only this loop (repeatable). Defaults to all of them."
)
@click.option("--run-immediately", is_flag=True, help="Each loop also checks once at startup.")
@workers_option
@click.option("-v", "--verbose", is_flag=True, help="Log more detail.")
def loops(config_path: Path, only: tuple[str, ...], run_immediately: bool, workers: int | None, verbose: bool) -> None:
    """Run the sync machine's loops (`sync-loop`, `stations-loop`) together, each in its own process, forever.

    A loop that exits is restarted, with a growing backoff while it keeps failing; one loop failing never stops the
    other. SIGTERM or SIGINT stops them all. Each loop stays the only writer of its prefixes, so run exactly one of
    these (in production, the `sync` Fly process group with --ha=false).
    """
    from upslope.supervisor import Child, Supervisor

    configure_logging(verbose)
    names = only or LOOPS
    supervisor = Supervisor([Child(name, child_argv(name, config_path, run_immediately, workers, verbose)) for name in names])

    async def run() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, supervisor.stop)
        await supervisor.run()

    asyncio.run(run())
