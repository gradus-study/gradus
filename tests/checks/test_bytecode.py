# MIT-licensed project file (not derived from DeepTutor sources).
"""The image must not compile its modules again in every process."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "checks" / "bytecode.py"


def _check(directory: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(directory), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONPYCACHEPREFIX", None)
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "sample_module"], env=env, capture_output=True, text=True
    )


def test_missing_and_outdated_bytecode_is_reported(tmp_path: Path) -> None:
    source = tmp_path / "sample_module.py"
    source.write_text("value = 1\n")
    assert str(source) in _check(tmp_path).stdout
    subprocess.run([sys.executable, "-m", "compileall", "-q", str(tmp_path)], check=True)
    assert str(source) not in _check(tmp_path).stdout
    os.utime(source, (1, 1))
    found = _check(tmp_path)
    assert found.returncode == 1 and str(source) in found.stdout
