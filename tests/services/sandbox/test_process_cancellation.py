# Modified by the Gradus project, 2026.
"""Cancellation must stop a tool process and the descendants holding its pipes."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shlex
import signal
import sys

import pytest

from deeptutor.services.sandbox.backends import RestrictedSubprocessBackend
from deeptutor.services.sandbox.spec import ExecRequest


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group regression")
@pytest.mark.parametrize("leader_exits", [False, True])
async def test_cancel_kills_tool_and_child(tmp_path: Path, leader_exits: bool) -> None:
    heartbeat = tmp_path / "heartbeat"
    pidfile = tmp_path / "child.pid"
    child = (
        "import threading; from pathlib import Path; "
        f"p=Path({str(heartbeat)!r}); "
        "p.write_text('running'); threading.Event().wait()"
    )
    parent = (
        "import subprocess,sys,threading; from pathlib import Path; "
        f"p=subprocess.Popen([sys.executable,'-c',{child!r}]); "
        f"Path({str(pidfile)!r}).write_text(str(p.pid)); __PARENT_WAIT__"
    )
    if leader_exits:
        parent = parent.replace("__PARENT_WAIT__", "sys.exit(0)")
    else:
        parent = parent.replace("__PARENT_WAIT__", "threading.Event().wait()")
    task = asyncio.create_task(
        RestrictedSubprocessBackend().exec(
            ExecRequest(command=shlex.join([sys.executable, "-c", parent]))
        )
    )

    async def wait_for_child() -> None:
        while not heartbeat.exists():
            await asyncio.sleep(0)

    try:
        await asyncio.wait_for(wait_for_child(), timeout=5)
        assert heartbeat.exists(), "child did not start"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 5)

        def child_is_running() -> bool:
            try:
                status = Path(f"/proc/{int(pidfile.read_text())}/stat")
                if status.exists():
                    state = status.read_text().rpartition(")")[2].split()[0]
                    return state != "Z"
                os.kill(int(pidfile.read_text()), 0)
                return True
            # The child can exit between the exists() check and the read.
            except (ProcessLookupError, FileNotFoundError):
                return False

        async def wait_for_child_exit() -> None:
            while child_is_running():
                await asyncio.sleep(0)

        await asyncio.wait_for(wait_for_child_exit(), timeout=5)
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass
