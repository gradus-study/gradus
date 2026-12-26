# MIT-licensed project file (not derived from DeepTutor sources).
"""Behavioral checks for the fill-blank worker's line protocol and parent entry point."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from deeptutor.learning import fill_blank

ROOT = Path(__file__).resolve().parents[3]
WORKER_SCRIPT = ROOT / "deeptutor/learning/fill_blank_worker.py"
FILL_BLANK_SCRIPT = ROOT / "deeptutor/learning/fill_blank.py"


def _run_worker(input_data: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(WORKER_SCRIPT),
            str(FILL_BLANK_SCRIPT),
            str(fill_blank.MEMORY_LIMIT_BYTES),
        ],
        input=input_data,
        capture_output=True,
        timeout=30,
        check=False,
    )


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


def test_bad_stored_answer_does_not_hide_a_later_valid_answer() -> None:
    decision = fill_blank.decide(["?", "x+1"], "1+x")

    assert (decision.verdict, decision.reason) == ("correct", None)
