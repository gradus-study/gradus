import os
from pathlib import Path
import subprocess

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"


@pytest.mark.parametrize("job_name", ["web", "chat-engine"])
@pytest.mark.parametrize("changed", [True, False])
def test_comment_scan_collects_package_changes_with_checkout_history(tmp_path, job_name, changed):
    _scan(tmp_path, job_name, changed)


@pytest.mark.parametrize("job_name", ["web", "chat-engine"])
def test_comment_scan_fails_before_node_when_parent_is_missing(tmp_path, job_name):
    _scan(tmp_path, job_name, True, depth=1)


def _scan(tmp_path, job_name, changed, depth=None):
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][job_name]
    checkout = next(
        step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")
    )
    configured_depth = checkout.get("with", {}).get("fetch-depth", 1)
    scan = next(
        step["run"] for step in job["steps"] if step.get("name", "").startswith("Scan changed")
    )
    package = job["defaults"]["run"]["working-directory"]
    relative_source = "new file.ts" if job_name == "web" else "src/new file.ts"
    origin = tmp_path / "origin"
    origin.mkdir()
    git = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
    subprocess.run([*git, "init", "-q"], cwd=origin, check=True)
    (origin / package).mkdir(parents=True)
    (origin / package / "keep.txt").write_text("base\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], cwd=origin, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=origin, check=True)
    source = origin / package / relative_source if changed else origin / "unrelated.ts"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("export const value = 1;\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], cwd=origin, check=True)
    subprocess.run([*git, "commit", "-qm", "change"], cwd=origin, check=True)
    clone = tmp_path / "clone"
    # actions/checkout reads fetch-depth 0 as the whole history.
    effective_depth = depth or configured_depth
    history = ["--depth", str(effective_depth)] if effective_depth else []
    subprocess.run(
        ["git", "clone", "-q", *history, origin.as_uri(), str(clone)],
        check=True,
    )
    # Node is the external boundary here; its file-list reader has separate CLI tests.
    binaries = tmp_path / "bin"
    binaries.mkdir()
    node = binaries / "node"
    node.write_text('#!/bin/sh\ntouch "$RUNNER_TEMP/node-called"\n', encoding="utf-8")
    node.chmod(0o755)
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", scan],
        cwd=clone / package,
        env={
            **os.environ,
            "RUNNER_TEMP": str(tmp_path),
            "PATH": f"{binaries}:{os.environ['PATH']}",
        },
        capture_output=True,
        text=True,
    )
    if depth == 1:
        assert result.returncode != 0
        assert "HEAD^1" in result.stderr
        assert not (tmp_path / "node-called").exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "node-called").exists()
        expected = relative_source.encode() + b"\0" if changed else b""
        assert (tmp_path / f"changed-{job_name}").read_bytes() == expected
