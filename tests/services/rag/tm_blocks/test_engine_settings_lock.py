"""``ocr_engines.json`` is guarded by a cross-process lock.

``OcrEngineSettings.save_ocr_chain`` reads the file, replaces one key and writes it back.  Two
workers doing that at the same moment used to be able to drop each other's key, because the
in-process lock says nothing about another process.  The store now holds ``<file>.lock``
(``fcntl.flock``, the same helper the OCR key store uses) across the read-modify-write.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from deeptutor.services.file_io import PathLock, atomic_write_json

_ROOT = Path(__file__).resolve().parents[4]

#: Runs ``save_ocr_chain`` in a child process and pauses between its read and its write, so the
#: parent can try to write another key exactly in that window.
_CHILD = """
import sys
import time
from pathlib import Path

from deeptutor.services.rag.tm_blocks import engine_config

target, ready, gate = (Path(arg) for arg in sys.argv[1:4])
publish = engine_config.atomic_write_json


def gated(path, payload):
    ready.write_text("ready", encoding="utf-8")
    deadline = time.monotonic() + 30  # noqa: TID251 -- bounds the child-process filesystem handshake
    while not gate.exists():
        if time.monotonic() > deadline:  # noqa: TID251 -- bounds the child-process filesystem handshake
            raise SystemExit("the parent never opened the gate")
        time.sleep(0.01)  # noqa: TID251 -- polls a cross-process filesystem handshake
    publish(path, payload)


engine_config.atomic_write_json = gated
engine_config.OcrEngineSettings.save_ocr_chain(["mineru-vlm", "manual"], target)
"""


def test_a_chain_save_keeps_a_key_written_by_another_process(tmp_path: Path):
    target = tmp_path / "ocr_engines.json"
    target.write_text(
        json.dumps({"cache_preference": ["mineru"], "ocr_chain": ["manual"]}), encoding="utf-8"
    )
    ready, gate = tmp_path / "ready", tmp_path / "gate"
    script = tmp_path / "save_chain.py"
    script.write_text(_CHILD, encoding="utf-8")
    child = subprocess.Popen(
        [sys.executable, str(script), str(target), str(ready), str(gate)],
        cwd=str(_ROOT),
        env={**os.environ, "PYTHONPATH": str(_ROOT)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 30  # noqa: TID251 -- bounds the child-process filesystem handshake
        while not ready.exists():
            assert child.poll() is None, child.stderr.read()
            assert time.monotonic() < deadline, "the child never reached its write"  # noqa: TID251 -- bounds the child-process filesystem handshake
            time.sleep(0.01)  # noqa: TID251 -- polls a cross-process filesystem handshake

        # The child has loaded its snapshot and is now waiting with the file lock held.
        outcome: dict[str, bool] = {}

        def other_worker() -> None:
            outcome["attempting"] = True
            with PathLock(target).locked():
                outcome["locked"] = True
                data = json.loads(target.read_text(encoding="utf-8"))
                data["cache_preference"] = ["paddlevl", "mineru"]
                atomic_write_json(target, data)
            outcome["done"] = True

        worker = threading.Thread(target=other_worker)
        worker.start()
        deadline = time.monotonic() + 30  # noqa: TID251 -- bounds the child-process filesystem handshake
        while "attempting" not in outcome:
            assert time.monotonic() < deadline, "the second writer never reached the lock"  # noqa: TID251 -- bounds the child-process filesystem handshake
            time.sleep(0.01)  # noqa: TID251 -- polls for the second process to reach the lock
        time.sleep(0.2)  # noqa: TID251 -- gives the worker time to attempt the held cross-process lock
        worker.join(timeout=1.0)
        assert "locked" not in outcome and not outcome.get("done"), (
            "the chain save did not hold the cross-process lock"
        )

        gate.write_text("go", encoding="utf-8")
        worker.join(timeout=30)
        assert not worker.is_alive(), "the second writer never got the lock back"
        _stdout, stderr = child.communicate(timeout=30)
        assert child.returncode == 0, stderr
    finally:
        if child.poll() is None:
            gate.write_text("go", encoding="utf-8")
            child.communicate(timeout=30)

    stored = json.loads(target.read_text(encoding="utf-8"))
    assert stored["ocr_chain"] == ["mineru-vlm", "manual"]
    assert stored["cache_preference"] == ["paddlevl", "mineru"]
    assert (tmp_path / "ocr_engines.json.lock").is_file()
