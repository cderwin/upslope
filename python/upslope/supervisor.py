"""Running several long-lived commands as child processes, restarting any that exit: `upslope loops`.

The sync machine runs the model sync (`sync-loop`) and the stations loop (`stations-loop`) side by side. Each is
its own process, so one running out of memory or crashing never takes the other down, and each keeps its own event
loop, timeouts and status. A child that exits is restarted after a backoff that grows while it keeps failing and
resets once it has run for a while. Stopping the supervisor (SIGTERM, as a deploy does) passes the signal on and
waits briefly for the children to exit before killing them.
"""

import asyncio
import signal
import time
from collections.abc import Awaitable, Callable, Sequence

from attrs import define, field

from upslope.logging import get_logger

logger = get_logger(__name__)


@define(frozen=True)
class Child:
    """A command to keep running.

    Attributes:
        name: Shown in the supervisor's logs, e.g. `sync`.
        argv: The command and its arguments.
    """

    name: str
    argv: Sequence[str]


Spawn = Callable[..., Awaitable[asyncio.subprocess.Process]]


@define
class Supervisor:
    """Keeps children running until stopped.

    Attributes:
        children: The commands.
        min_backoff: Seconds before restarting a child that exited.
        max_backoff: Most seconds between restarts; the wait doubles with each failure in a row up to this.
        healthy_after: Seconds a child must run for its next exit to count as the first in a row again.
        stop_timeout: Seconds to wait for children to exit after passing on a stop before killing them.
        spawn: Starts a child process, for tests.
    """

    children: Sequence[Child]
    min_backoff: float = 5.0
    max_backoff: float = 300.0
    healthy_after: float = 600.0
    stop_timeout: float = 20.0
    spawn: Spawn = asyncio.create_subprocess_exec
    starts: dict[str, int] = field(factory=dict, init=False)
    _processes: dict[str, asyncio.subprocess.Process] = field(factory=dict, init=False)
    _stopping: asyncio.Event = field(factory=asyncio.Event, init=False)

    def stop(self) -> None:
        """Stop every child (SIGTERM) and return from `run` once they've exited."""
        if self._stopping.is_set():
            return
        logger.info("stopping %s", ", ".join(self._processes) or "nothing")
        self._stopping.set()
        for process in self._processes.values():
            _signal(process, signal.SIGTERM)

    async def run(self) -> None:
        """Run the children until `stop` is called (or this is cancelled, which kills them)."""
        tasks = [asyncio.create_task(self._keep(child), name=f"supervise-{child.name}") for child in self.children]
        try:
            await self._stopping.wait()
            try:
                async with asyncio.timeout(self.stop_timeout):
                    await asyncio.gather(*tasks)
            except TimeoutError:
                logger.warning("children still running after %.0fs; killing them", self.stop_timeout)
        finally:
            for process in self._processes.values():
                _signal(process, signal.SIGKILL)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _keep(self, child: Child) -> None:
        failures = 0
        while not self._stopping.is_set():
            self.starts[child.name] = self.starts.get(child.name, 0) + 1
            started = time.monotonic()
            try:
                process = await self.spawn(*child.argv)
            except OSError:
                logger.exception("could not start %s", child.name)
                code: int | None = None
            else:
                self._processes[child.name] = process
                logger.info("started %s (pid %d)", child.name, process.pid)
                if self._stopping.is_set():
                    # `stop` ran while this was starting, so it didn't signal it
                    _signal(process, signal.SIGTERM)
                code = await process.wait()
                self._processes.pop(child.name, None)
            if self._stopping.is_set():
                logger.info("%s exited (%s)", child.name, code)
                return
            failures = 1 if time.monotonic() - started >= self.healthy_after else failures + 1
            delay = min(self.max_backoff, self.min_backoff * 2 ** (failures - 1))
            logger.error("%s exited (%s), %d time(s) in a row; restarting in %.0fs", child.name, code, failures, delay)
            try:
                async with asyncio.timeout(delay):
                    await self._stopping.wait()
            except TimeoutError:
                pass


def _signal(process: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    if process.returncode is None:
        try:
            process.send_signal(sig)
        except ProcessLookupError:
            pass
