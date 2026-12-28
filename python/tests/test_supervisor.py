"""The supervisor behind `upslope loops`: children restarted, stopped and killed."""

import asyncio
import sys
import time

from upslope.cli.loops import child_argv
from upslope.supervisor import Child, Supervisor


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


SLEEPS = python("import time; time.sleep(30)")
EXITS = python("raise SystemExit(3)")
IGNORES_TERM = python("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(30)")


async def run_for(supervisor: Supervisor, seconds: float) -> float:
    """Run the supervisor, stop it after `seconds`, and return how long stopping took."""
    task = asyncio.create_task(supervisor.run())
    await asyncio.sleep(seconds)
    started = time.monotonic()
    supervisor.stop()
    await asyncio.wait_for(task, 10)
    return time.monotonic() - started


def test_a_child_that_exits_is_restarted_and_the_others_keep_running() -> None:
    supervisor = Supervisor([Child("flaky", EXITS), Child("steady", SLEEPS)], min_backoff=0.05, max_backoff=0.1)
    stopping = asyncio.run(run_for(supervisor, 0.6))
    assert supervisor.starts["flaky"] >= 3
    assert supervisor.starts["steady"] == 1
    assert stopping < 5  # SIGTERM stopped the sleeping child


def test_restarts_back_off_while_a_child_keeps_failing() -> None:
    supervisor = Supervisor([Child("flaky", EXITS)], min_backoff=0.1, max_backoff=10)
    asyncio.run(run_for(supervisor, 0.6))
    # waits of 0.1, 0.2, 0.4 s: three starts in 0.6 s, where a steady 0.1 s would give five or six
    assert 2 <= supervisor.starts["flaky"] <= 3


def test_a_child_ignoring_sigterm_is_killed_after_the_timeout() -> None:
    supervisor = Supervisor([Child("stubborn", IGNORES_TERM)], stop_timeout=0.3)
    stopping = asyncio.run(run_for(supervisor, 0.4))
    assert 0.25 < stopping < 5


def test_a_command_that_cant_start_is_retried() -> None:
    supervisor = Supervisor([Child("missing", ["/nonexistent/upslope"])], min_backoff=0.05, max_backoff=0.05)
    asyncio.run(run_for(supervisor, 0.5))
    assert supervisor.starts["missing"] >= 3


def test_loops_run_each_loop_with_this_interpreter(tmp_path) -> None:
    config = tmp_path / "forecast.yaml"
    assert child_argv("sync", config, True, 2, False) == [
        sys.executable, "-m", "upslope.cli.main", "sync-loop", "--config", str(config), "--run-immediately", "--workers", "2",
    ]
    assert child_argv("stations", config, False, 2, True) == [
        sys.executable, "-m", "upslope.cli.main", "stations-loop", "--config", str(config), "--verbose",
    ]


def test_a_child_starting_while_stopping_is_still_stopped() -> None:
    async def scenario() -> float:
        spawning = asyncio.Event()
        supervisor: Supervisor

        async def slow_spawn(*argv: str) -> asyncio.subprocess.Process:
            spawning.set()
            await asyncio.sleep(0.2)  # stop() lands while this child is starting
            return await asyncio.create_subprocess_exec(*argv)

        supervisor = Supervisor([Child("late", SLEEPS)], stop_timeout=5, spawn=slow_spawn)
        task = asyncio.create_task(supervisor.run())
        await spawning.wait()
        started = time.monotonic()
        supervisor.stop()
        await asyncio.wait_for(task, 10)
        return time.monotonic() - started

    # without the late SIGTERM, the sleeping child runs until it's killed at the 5 s timeout
    assert asyncio.run(scenario()) < 2
