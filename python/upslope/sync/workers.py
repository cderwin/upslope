"""What the sync runs in worker processes: archiving a run and drawing frames, the CPU-heavy steps (decoding GRIB,
standardizing, warping, encoding tiles), so they run in parallel rather than taking turns on the GIL.

Workers are started with `spawn`, so each imports what it needs and opens its own sources; tasks pass paths and
small values, never arrays.
"""

import os
from concurrent.futures import Executor, ProcessPoolExecutor
from datetime import datetime
from multiprocessing import get_context
from pathlib import Path

from upslope.archive.run import RunResult, archive_run
from upslope.config import ForecastConfig

# Per worker process, kept for its HTTP clients; each run's dataset snapshots are dropped after it (`end_check`), so
# a worker that archives a run in a later check sees newly published data
_sources: dict | None = None


def worker_count() -> int:
    """Worker processes to start: one per CPU."""
    return max(1, os.cpu_count() or 1)


def start_pool(workers: int | None = None) -> Executor:
    """A pool of worker processes for the sync's heavy steps."""
    return ProcessPoolExecutor(max_workers=workers or worker_count(), mp_context=get_context("spawn"))


def _worker_sources() -> dict:
    global _sources
    if _sources is None:
        from upslope.sync.sources import build_sources

        _sources = build_sources()
    return _sources


def archive_in_worker(config: ForecastConfig, model_id: str, initialized: datetime, folder: Path, now: datetime) -> tuple[RunResult, Path]:
    """Archive one run into a local store under `folder` (see `upslope.archive.run.archive_run`)."""
    from upslope.archive.sources.openmeteo import OpenMeteoRunSource

    model = config.model(model_id)
    if model is None:
        raise ValueError(f"unknown model {model_id}")
    sources = _worker_sources()
    openmeteo = sources["openmeteo"]
    try:
        return archive_run(
            config, model, sources[model.source.kind], initialized, folder, now,
            openmeteo if isinstance(openmeteo, OpenMeteoRunSource) else None,
        )
    finally:
        for source in sources.values():
            source.end_check()
