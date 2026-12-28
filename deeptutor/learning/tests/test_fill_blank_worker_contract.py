# MIT-licensed project file (not derived from DeepTutor sources).
"""Behavioral checks for the fill-blank worker's line protocol and parent entry point."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from deeptutor.learning import fill_blank

ROOT = Path(__file__).resolve().parents[3]
WORKER_SCRIPT = ROOT / "deeptutor/learning/fill_blank_worker.py"
FILL_BLANK_SCRIPT = ROOT / "deeptutor/learning/fill_blank.py"


def _run_worker(
    input_data: bytes,
    *,
    module_path: Path = FILL_BLANK_SCRIPT,
    memory_limit: int = fill_blank.MEMORY_LIMIT_BYTES,
) -> subprocess.CompletedProcess[bytes]:
    command = [
        sys.executable,
        "-I",
        str(WORKER_SCRIPT),
        str(module_path),
        str(memory_limit),
    ]
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    try:
        stdout, stderr = process.communicate(input_data)
    finally:
        if process.poll() is None:  # pragma: no cover -- cleanup if communication is interrupted
            process.kill()
            process.wait()
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def _write_limited_worker_module(tmp_path: Path) -> Path:
    module_path = tmp_path / "limited_worker_module.py"
    module_path.write_text(
        FILL_BLANK_SCRIPT.read_text(encoding="utf-8") + "\n"
        "import resource\n"
        "from types import SimpleNamespace\n"
        # CPU accounting is an external clock; advance it without burning CPU in the test.
        "resource.getrusage = lambda who: SimpleNamespace(ru_utime=7.0, ru_stime=0.25)\n"
        "_original_compute = _compute\n"
        "def _compute(standards, answer):\n"
        "    if answer[0] == 'x':\n"
        "        import mmap\n"
        # Free-threaded Python can serve bytearray from already reserved allocator arenas.
        "        with mmap.mmap(-1, 32 * 1024 * 1024):\n"
        "            pass\n"
        "    if answer[0] == 'y':\n"
        "        import signal\n"
        # A missing or wrong CPU limit must produce a normal result and fail the test.
        "        if resource.getrlimit(resource.RLIMIT_CPU) == (10, resource.RLIM_INFINITY):\n"
        "            signal.raise_signal(signal.SIGXCPU)\n"
        "    return _original_compute(standards, answer)\n",
        encoding="utf-8",
    )
    return module_path


@pytest.fixture
def limited_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fill_blank._shutdown_pool()
    # The existing __file__ seam selects the compute module passed to the real worker script.
    monkeypatch.setattr(fill_blank, "__file__", str(_write_limited_worker_module(tmp_path)))
    monkeypatch.setattr(fill_blank, "MEMORY_LIMIT_BYTES", 1024 * 1024)
    monkeypatch.setattr(fill_blank, "POOL_SIZE", 1)
    try:
        yield
    finally:
        fill_blank._shutdown_pool()


def test_worker_returns_task_results_in_input_order() -> None:
    tasks = (
        {"standards": ["x+1"], "answer": "1+x"},
        {"standards": ["x+1"], "answer": "x+2"},
    )
    input_data = b"".join(json.dumps(task).encode() + b"\n" for task in tasks)

    completed = _run_worker(input_data)

    assert completed.returncode == 0
    assert completed.stdout.splitlines() == [
        b"ready",
        b'["correct", null]',
        b'["defer", "not_equal_nonliteral"]',
    ]


def test_worker_reports_bad_input_and_exits() -> None:
    completed = _run_worker(b"not-json\n")

    assert completed.returncode == 1
    assert completed.stdout.splitlines() == [b"ready", b"null"]


@pytest.mark.parametrize("answer", ["x", "y"], ids=["address-space", "configured-cpu-signal"])
def test_resource_limit_fails_only_the_current_question_in_pool(limited_pool, answer: str) -> None:
    failed = fill_blank.decide([answer], answer)
    next_question = fill_blank.decide(["x+1"], "1+x")

    assert (failed.verdict, failed.reason, failed.feedback) == (None, "timeout", "")
    assert (next_question.verdict, next_question.reason, next_question.feedback) == (
        "correct",
        None,
        "确定性等价：学生答案与标准答案化简后相等。",
    )


def test_pool_allows_allocation_within_address_space_budget(limited_pool, monkeypatch) -> None:
    monkeypatch.setattr(fill_blank, "MEMORY_LIMIT_BYTES", 64 * 1024 * 1024)

    decision = fill_blank.decide(["x"], "x")

    assert (decision.verdict, decision.reason, decision.feedback) == (
        "correct",
        None,
        "确定性等价：学生答案与标准答案化简后相等。",
    )


def test_bad_stored_answer_does_not_hide_a_later_valid_answer() -> None:
    decision = fill_blank.decide(["?", "x+1"], "1+x")

    assert (decision.verdict, decision.reason) == ("correct", None)
