# Modified by the Gradus project, 2026.
"""Contract tests for the image release workflow."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
IMAGE_WORKFLOW = REPOSITORY_ROOT / ".github" / "workflows" / "release-image.yml"
PRODUCT_VERSION_FILE = REPOSITORY_ROOT / "deeptutor" / "gradus_version.py"


def test_release_image_workflow_contract(tmp_path: Path) -> None:
    document = yaml.safe_load(IMAGE_WORKFLOW.read_text(encoding="utf-8"))
    triggers = document.get("on", document[True])
    assert set(triggers) == {"workflow_dispatch", "push"}
    assert triggers["push"]["tags"] == ["gradus-v*"]
    assert triggers["workflow_dispatch"]["inputs"]["version"]["required"] is True
    assert document["permissions"] == {"contents": "read"}
    assert document["jobs"]["build"]["permissions"] == {"contents": "read", "packages": "write"}

    steps = document["jobs"]["build"]["steps"]
    actions = [step["uses"] for step in steps if "uses" in step]
    assert all("@" in action and len(action.rsplit("@", 1)[1].split()[0]) == 40 for action in actions)
    assert {action.split("@", 1)[0] for action in actions} == {
        "actions/checkout",
        "docker/setup-buildx-action",
        "docker/login-action",
        "docker/build-push-action",
    }
    build = next(step for step in steps if step.get("id") == "image")
    assert "org.opencontainers.image.source=" in build["with"]["labels"]
    owner = next(step for step in steps if step.get("id") == "owner")
    assert "${REPOSITORY_OWNER,,}" in owner["run"]
    summary = next(step for step in steps if "GITHUB_STEP_SUMMARY" in step.get("run", ""))
    assert "IMAGE@$DIGEST" in summary["run"]

    validator = next(step for step in steps if step.get("id") == "version")
    script = validator["run"]
    product_version = re.search(
        r'^PRODUCT_VERSION = "([^"]+)"$', PRODUCT_VERSION_FILE.read_text(encoding="utf-8"), re.M
    ).group(1)
    for event_name, version in (
        ("push", f"gradus-v{product_version}"),
        ("workflow_dispatch", product_version),
    ):
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=REPOSITORY_ROOT,
            env={
                **os.environ,
                "EVENT_NAME": event_name,
                "REF_NAME": version,
                "INPUT_VERSION": version,
                "PRODUCT_VERSION_FILE": str(PRODUCT_VERSION_FILE.relative_to(REPOSITORY_ROOT)),
                "GITHUB_OUTPUT": str(tmp_path / "valid-output"),
            },
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
    for event_name, version in (
        ("push", "gradus-v0.2.0"),
        ("workflow_dispatch", "0.2.0"),
    ):
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=REPOSITORY_ROOT,
            env={
                **os.environ,
                "EVENT_NAME": event_name,
                "REF_NAME": version,
                "INPUT_VERSION": version,
                "PRODUCT_VERSION_FILE": str(PRODUCT_VERSION_FILE.relative_to(REPOSITORY_ROOT)),
                "GITHUB_OUTPUT": str(tmp_path / "mismatch-output"),
            },
            capture_output=True, text=True,
        )
        assert result.returncode != 0
    invalid_version_file = tmp_path / "invalid-gradus-version.py"
    for version in ("01.2.3", "1.2.3....", "1.2.3--", "1.2"):
        invalid_version_file.write_text(f'PRODUCT_VERSION = "{version}"\n', encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=REPOSITORY_ROOT,
            env={**os.environ, "EVENT_NAME": "workflow_dispatch", "INPUT_VERSION": version,
                 "PRODUCT_VERSION_FILE": str(invalid_version_file),
                 "GITHUB_OUTPUT": str(tmp_path / "invalid-output")},
            capture_output=True, text=True,
        )
        assert result.returncode != 0

    for malformed_source in (
        '# PRODUCT_VERSION = "0.2.1"\n',
        'PRODUCT_VERSION: str = "0.2.1"\n',
        'PRODUCT_VERSION = "0.2.1"\nPRODUCT_VERSION = "0.2.1"\n',
    ):
        invalid_version_file.write_text(malformed_source, encoding="utf-8")
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=REPOSITORY_ROOT,
            env={**os.environ, "EVENT_NAME": "workflow_dispatch", "INPUT_VERSION": "0.2.1",
                 "PRODUCT_VERSION_FILE": str(invalid_version_file),
                 "GITHUB_OUTPUT": str(tmp_path / "malformed-output")},
            capture_output=True, text=True,
        )
        assert result.returncode != 0


def test_docker_frontend_builder_copies_product_version_source() -> None:
    dockerfile = (REPOSITORY_ROOT / "Dockerfile").read_text(encoding="utf-8")
    frontend_stage = dockerfile.split("# Stage 1b:", maxsplit=1)[0]

    assert "COPY deeptutor/gradus_version.py /app/deeptutor/gradus_version.py" in frontend_stage
    assert "COPY deeptutor/__version__.py" not in frontend_stage
