"""Offline tests for the host Casdoor watchdog restart budget."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path


WATCHDOG = (
    Path(__file__).parents[2] / "deploy" / "prod" / "scripts" / "casdoor-watchdog.sh"
)


def _fake_docker(directory: Path) -> Path:
    script = directory / "docker"
    script.write_text(
        """#!/bin/sh
set -eu
state=${FAKE_DOCKER_STATE:?}
case "$1" in
  inspect)
    restart_count=$(sed -n '1p' "$state")
    health=$(sed -n '2p' "$state")
    printf '%s|running|%s\\n' "$restart_count" "$health"
    ;;
  restart)
    count=$(sed -n '1p' "$state")
    # Manual docker restart does not increment Docker's RestartCount; it is
    # tracked separately by the watchdog.
    printf '%s\\nunhealthy\\n' "$count" > "$state"
    ;;
  stop)
    printf '%s\\nstopped\\n' "$(sed -n '1p' "$state")" > "$state"
    ;;
  *)
    exit 64
    ;;
esac
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _run(state: Path, state_dir: Path, fake_bin: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{fake_bin.parent}:{env['PATH']}",
            "FAKE_DOCKER_STATE": str(state),
            "CASDOOR_WATCHDOG_STATE_DIR": str(state_dir),
            "CASDOOR_WATCHDOG_COOLDOWN_SECONDS": "0",
        }
    )
    return subprocess.run(
        [str(WATCHDOG)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def test_watchdog_counts_its_three_restarts_then_trips() -> None:
    # The production script intentionally rejects /tmp; keep this fixture in
    # the checkout and let TemporaryDirectory remove it after the test.
    with tempfile.TemporaryDirectory(prefix=".casdoor-watchdog-", dir=Path.cwd()) as directory:
        root = Path(directory)
        state = root / "docker-state"
        state.write_text("0\nunhealthy\n", encoding="utf-8")
        # Keep the fake executable outside the state directory to mirror a host CLI.
        fake_docker_dir = root / "fake-bin"
        fake_docker_dir.mkdir()
        fake_docker = _fake_docker(fake_docker_dir)
        state_dir = root / "watchdog-state"

        assert _run(state, state_dir, fake_docker).returncode == 0
        assert _run(state, state_dir, fake_docker).returncode == 0
        assert _run(state, state_dir, fake_docker).returncode == 0
        result = _run(state, state_dir, fake_docker)

        assert result.returncode == 2
        assert "restart budget exhausted" in result.stderr
        assert "stopped" in state.read_text(encoding="utf-8")


def test_watchdog_counts_runtime_restart_count_delta() -> None:
    with tempfile.TemporaryDirectory(prefix=".casdoor-watchdog-", dir=Path.cwd()) as directory:
        root = Path(directory)
        state = root / "docker-state"
        state.write_text("0\nhealthy\n", encoding="utf-8")
        fake_docker_dir = root / "fake-bin"
        fake_docker_dir.mkdir()
        fake_docker = _fake_docker(fake_docker_dir)
        state_dir = root / "watchdog-state"

        assert _run(state, state_dir, fake_docker).returncode == 0
        state.write_text("3\nhealthy\n", encoding="utf-8")
        result = _run(state, state_dir, fake_docker)

        assert result.returncode == 2
        assert "restart budget exhausted" in result.stderr
