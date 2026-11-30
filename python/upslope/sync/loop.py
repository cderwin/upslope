"""The sync process (`upslope sync-loop`): checks every model for new runs on a schedule.

It runs apart from the web server (its own Fly process group and machine), so archiving and drawing never slow
down requests. The two share only the buckets: the sync is the only writer of `archive/` in the private bucket and
of `forecasts/` in the public one, including `forecasts/status.json`, which the server reads for `/fx/status`.

Nothing that goes wrong in a check stops the loop. A model's failure is confined to that model, a check that runs
too long is stopped (what it finished is kept, and the next check carries on), and any other error is logged and
recorded in the status. Every log line of a check is tagged `[check N]`, and a model's lines also `[<model id>]`,
so a check can be followed through the interleaved logs of models synced concurrently.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection
from concurrent.futures import Executor
from datetime import UTC, datetime, timedelta

from attrs import define, evolve, field

from upslope.archive.store import ArchiveStore
from upslope.clients.annotations import AnnotationStore
from upslope.clients.forecasts import ForecastStore
from upslope.clients.storage import StorageClient
from upslope.config import ForecastConfig
from upslope.logging import get_logger, log_context
from upslope.schedule import run_on_schedule, seconds_until_next
from upslope.sync.driver import SyncDriver, describe
from upslope.sync.manifest import ModelSyncStatus, SyncStatus

logger = get_logger(__name__)

# How often to look for new runs. Upstreams publish a run over an hour or more and only complete runs are synced,
# so this bounds how late a run is synced after it completes; a check with nothing new costs a few small requests.
DEFAULT_INTERVAL = timedelta(minutes=15)
# Most time a check may take: a little past a model's own limit (MODEL_TIMEOUT). Every request has its own timeout;
# this catches anything that still hangs.
CHECK_TIMEOUT = timedelta(minutes=65)
# How late a check may start or finish before the status calls the sync overdue
OVERDUE_GRACE = timedelta(minutes=10)


def build_driver(config: ForecastConfig, storage: StorageClient, public_storage: StorageClient, executor: Executor) -> SyncDriver:
    """Create the sync driver: the archive and annotations are in the private `storage`, map forecasts go to
    `public_storage`, and the heavy steps run on `executor`."""
    from upslope.models.uw_wrf.image_client import ImageClient
    from upslope.sync.sources import build_sources

    return SyncDriver(
        config=config,
        sources=build_sources(),
        archive=ArchiveStore(storage),
        forecasts=ForecastStore(public_storage),
        executor=executor,
        annotations=AnnotationStore(storage),
        images=ImageClient(),
    )


@define
class SyncLoop:
    """Runs sync checks on the clock and records each one's outcome in `forecasts/status.json`.

    Attributes:
        driver: The sync.
        interval: Time between checks; should divide a day evenly.
        check_timeout: Most time a check may take before it's stopped.
        now: Clock, for tests.
        sleep: Sleep function, for tests.
    """

    driver: SyncDriver
    interval: timedelta = DEFAULT_INTERVAL
    check_timeout: timedelta = CHECK_TIMEOUT
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    checks: int = field(default=0, init=False)
    status: SyncStatus | None = field(default=None, init=False)

    @property
    def store(self) -> ForecastStore:
        return self.driver.forecasts

    def next_check(self, after: datetime) -> datetime:
        """When the next check is due after `after`: the next slot on the clock."""
        return after + timedelta(seconds=seconds_until_next(after, self.interval))

    async def run_forever(self, run_immediately: bool = False) -> None:
        """Run a check at every slot (e.g. :00, :15, ...), forever. Only cancellation stops it.

        A check that runs past the next slot makes the loop skip to the one after, so checks never overlap.

        Args:
            run_immediately: Also run a check right away, before waiting for the first slot.
        """
        self.status = await self._read_status()
        logger.info("sync started: checking every %s, each check limited to %s", self.interval, self.check_timeout)

        async def check() -> None:
            await self.run_check()

        await run_on_schedule(check, self.interval, self.now, self.sleep, run_immediately)

    async def run_check(self, models: Collection[str] | None = None, force: bool = False) -> SyncStatus:
        """Run one check and record its outcome. Never raises, except when cancelled.

        Args:
            models: Ids of the models to check; None for all.
            force: Archive and draw each model's newest run again.

        Returns:
            The status written at the end of the check.
        """
        self.checks += 1
        with log_context(f"check {self.checks}"):
            started = self.now()
            start = time.monotonic()
            previous = self.status
            logger.info("check started")
            self.status = SyncStatus(
                state="running",
                check=self.checks,
                started_at=started,
                overdue_after=started + self.check_timeout + OVERDUE_GRACE,
                last_success_at=previous.last_success_at if previous else None,
                consecutive_failures=previous.consecutive_failures if previous else 0,
                models=previous.models if previous else [],
            )
            await self._write_status(self.status)

            results: list[ModelSyncStatus] | None = None
            error: str | None = None
            try:
                async with asyncio.timeout(self.check_timeout.total_seconds()):
                    results = await self.driver.run(models, force=force)
            except TimeoutError:
                error = f"check stopped after {self.check_timeout}; carries on at the next check"
                logger.error("%s", error)
            except Exception as e:
                error = f"check failed: {describe(e)}"
                logger.exception("check failed")

            finished = self.now()
            failed = error is not None or any(result.state == "failed" for result in results or ())
            next_check = self.next_check(finished)
            self.status = evolve(
                self.status,
                state="failed" if failed else "ok",
                finished_at=finished,
                next_check_at=next_check,
                overdue_after=next_check + OVERDUE_GRACE,
                last_success_at=self.status.last_success_at if failed else finished,
                consecutive_failures=self.status.consecutive_failures + 1 if failed else 0,
                error=error,
                models=_merge(self.status.models, results) if results is not None else self.status.models,
            )
            self._log_summary(results, time.monotonic() - start)
            await self._write_status(self.status)
            return self.status

    def _log_summary(self, results: list[ModelSyncStatus] | None, seconds: float) -> None:
        status = self.status
        assert status is not None
        if results is None:
            logger.error("check finished in %.1fs without syncing (%d failed in a row)", seconds, status.consecutive_failures)
            return
        failed = [result.id for result in results if result.state == "failed"]
        skipped = [result.id for result in results if result.state == "skipped"]
        logger.log(
            logging.WARNING if failed else logging.INFO,
            "check finished in %.1fs: %d runs archived, %d drawn%s%s",
            seconds,
            sum(len(result.archived) for result in results),
            sum(1 for result in results if result.drawn),
            f"; failed: {', '.join(failed)}" if failed else "",
            f"; skipped: {', '.join(skipped)}" if skipped else "",
        )

    async def _read_status(self) -> SyncStatus | None:
        try:
            return await asyncio.to_thread(self.store.read_status)
        except Exception:
            logger.exception("could not read the previous sync status; starting afresh")
            return None

    async def _write_status(self, status: SyncStatus) -> None:
        # the status is for watching the sync; failing to write it must not stop a check
        try:
            await asyncio.to_thread(self.store.write_status, status)
        except Exception:
            logger.exception("could not write the sync status")


def _merge(previous: list[ModelSyncStatus], results: list[ModelSyncStatus]) -> list[ModelSyncStatus]:
    """The models' outcomes after a check of some of them: the new ones, and the previous ones for the rest."""
    updated = {result.id: result for result in results}
    kept = [status for status in previous if status.id not in updated]
    return [*kept, *results]
