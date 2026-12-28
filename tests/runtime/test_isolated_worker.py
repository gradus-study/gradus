# Modified by the Gradus project, 2026.
"""Cross-platform lifecycle tests for short-lived heavy workers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

from deeptutor.runtime import isolated_worker
from deeptutor.runtime.isolated_worker import (
    IsolatedWorkerError,
    IsolatedWorkerTimeout,
    run_in_isolated_process,
    run_in_isolated_process_sync,
)
from deeptutor.utils.document_extractor import (
    EmptyDocumentError,
    extract_text_from_path_isolated,
)


def test_sync_worker_returns_a_pickled_result() -> None:
    assert run_in_isolated_process_sync("operator:add", 20, 22, timeout=5) == 42


@pytest.mark.asyncio
async def test_async_worker_preserves_remote_error_details() -> None:
    with pytest.raises(IsolatedWorkerError) as raised:
        await run_in_isolated_process("builtins:int", "not-an-int", timeout=5)
    assert raised.value.remote_module == "builtins"
    assert raised.value.remote_type == "ValueError"
    assert "not-an-int" in str(raised.value)


@pytest.mark.asyncio
async def test_worker_timeout_terminates_the_child() -> None:
    with pytest.raises(IsolatedWorkerTimeout):
        await run_in_isolated_process("time:sleep", 10, timeout=0.05)


@pytest.mark.asyncio
async def test_worker_cancellation_terminates_the_child(monkeypatch) -> None:
    real_create_process = asyncio.create_subprocess_exec
    spawned = asyncio.Event()

    async def create_process(*args, **kwargs):
        process = await real_create_process(*args, **kwargs)
        spawned.set()
        return process

    class AsyncioProxy:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        create_subprocess_exec = staticmethod(create_process)

    monkeypatch.setattr(isolated_worker, "asyncio", AsyncioProxy())
    task = asyncio.create_task(run_in_isolated_process("time:sleep", 10, timeout=20))
    await asyncio.wait_for(spawned.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_document_wrapper_restores_public_error_type(tmp_path: Path) -> None:
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    with pytest.raises(EmptyDocumentError) as raised:
        await extract_text_from_path_isolated(empty, timeout=5)
    assert raised.value.filename == "empty.txt"


def test_child_allocation_does_not_raise_parent_rss_plateau() -> None:
    pytest.importorskip("psutil")
    probe = """
import gc
import psutil
from deeptutor.runtime.isolated_worker import run_in_isolated_process_sync

process = psutil.Process()
before = process.memory_info().rss
for _ in range(3):
    result = run_in_isolated_process_sync(
        "tests._support.worker_tasks:allocate_bytes",
        64 * 1024 * 1024,
        timeout=10,
    )
    assert result == 64 * 1024 * 1024
gc.collect()
print(process.memory_info().rss - before)
"""
    completed = subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-c", probe],
        check=True,
        capture_output=True,
        text=True,
        timeout=45,
    )
    retained_bytes = int(completed.stdout.strip())
    # Measure in a dedicated process so allocations from earlier pytest tests
    # cannot be mistaken for memory retained by the isolated worker protocol.
    assert retained_bytes < 20 * 1024 * 1024


def test_text_only_parser_writes_result_from_worker(tmp_path: Path) -> None:
    from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser

    source = tmp_path / "source.txt"
    source.write_text("isolated parser output", encoding="utf-8")
    workdir = tmp_path / "work"
    workdir.mkdir()
    TextOnlyParser().parse(source, workdir, config={})
    assert (workdir / "source.md").read_text(encoding="utf-8") == "isolated parser output"


@pytest.fixture
def adopts_orphans() -> Iterator[None]:
    """Stand in for a container's first process, which does not collect a dead orphan at once."""
    import ctypes

    prctl = ctypes.CDLL(None).prctl
    assert prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    yield
    prctl(36, 0, 0, 0, 0)


def _leave_behind(script: str) -> tuple[str, list[str]]:
    """A call that returns the process id of a helper it leaves running."""
    return "subprocess:check_output", ["sh", "-c", f"{script} >/dev/null 2>&1 & echo $!"]


def _state(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]


@pytest.mark.skipif(sys.platform != "linux", reason="needs a child subreaper")
@pytest.mark.asyncio
@pytest.mark.parametrize("in_loop", [True, False])
async def test_a_dead_helper_nobody_collected_does_not_delay_the_result(
    adopts_orphans: None, in_loop: bool
) -> None:
    call = _leave_behind("sleep 60")
    if in_loop:
        helper = int(await run_in_isolated_process(*call))
    else:
        helper = int(run_in_isolated_process_sync(*call))
    try:
        assert _state(helper) == "Z"
        assert isolated_worker._group_running(os.getpgid(helper)) is False
    finally:
        os.waitpid(helper, 0)


@pytest.mark.skipif(sys.platform != "linux", reason="needs a child subreaper")
@pytest.mark.asyncio
async def test_a_helper_that_ignores_the_stop_request_is_still_killed(
    adopts_orphans: None,
) -> None:
    helper = int(await run_in_isolated_process(*_leave_behind("trap '' TERM; sleep 60")))
    _, status = os.waitpid(helper, 0)
    assert os.WTERMSIG(status) == signal.SIGKILL
