"""Registration and import-boundary tests for the tm_mastery extension."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.core.capability_protocol import TurnCapability
from deeptutor.runtime.bootstrap.builtin_capabilities import BUILTIN_CAPABILITY_SPECS
from deeptutor.runtime.registry.capability_registry import CapabilityRegistry

ENTRY_POINT_VALUE = "deeptutor.adapters.tm_service.capability:TmMasteryCapability"


def _register_tm_mastery(monkeypatch):
    def load_group(_group, coerce, **_kwargs):
        value = coerce("tm_mastery", TmMasteryCapability)
        return [value] if value is not None else []

    monkeypatch.setattr(
        "deeptutor.runtime.registry.capability_registry.load_entry_point_group",
        load_group,
    )


def test_entry_point_is_declared_exactly_once():
    repo_root = Path(__file__).resolve().parents[2]
    with (repo_root / "pyproject.toml").open("rb") as project_file:
        project = tomllib.load(project_file)
    extensions = project["project"]["entry-points"]["deeptutor.extensions"]
    assert extensions["tm_mastery"] == ENTRY_POINT_VALUE


def test_registry_discovers_tm_mastery_and_keeps_builtin_mastery_path(monkeypatch):
    _register_tm_mastery(monkeypatch)
    assert "tm_mastery" not in BUILTIN_CAPABILITY_SPECS
    assert "mastery_path" in BUILTIN_CAPABILITY_SPECS

    registry = CapabilityRegistry()
    registry.load_builtins()
    registry.load_plugins()

    capability = registry.get("tm_mastery")
    assert isinstance(capability, TurnCapability)
    assert isinstance(capability, TmMasteryCapability)
    assert capability.manifest.name == "tm_mastery"
    assert capability.manifest.stages == ["tm_service", "responding"]
    assert capability.manifest.tools_used == []

    builtin = registry.get("mastery_path")
    assert builtin is not None
    assert builtin.manifest.name == "mastery_path"
    assert not isinstance(builtin, TmMasteryCapability)


def test_registry_creates_a_fresh_tm_mastery_instance_per_get(monkeypatch):
    _register_tm_mastery(monkeypatch)
    registry = CapabilityRegistry()
    registry.load_builtins()
    first = registry.get("tm_mastery")
    second = registry.get("tm_mastery")
    assert isinstance(first, TmMasteryCapability)
    assert isinstance(second, TmMasteryCapability)
    assert first is not second


def test_capability_import_needs_no_tm_environment():
    env = {key: value for key, value in os.environ.items() if not key.startswith("TM_SERVICE_")}
    repo_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import deeptutor.adapters.tm_service.capability as m; "
                "print(m.TmMasteryCapability.manifest.name)"
            ),
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "tm_mastery"


def test_manifest_is_the_required_static_contract():
    manifest = TmMasteryCapability.manifest
    assert manifest.name == "tm_mastery"
    assert manifest.description == (
        "Teaching-Manifold mastery turn relayed to the standalone tm-service."
    )
    assert manifest.stages == ["tm_service", "responding"]
    assert manifest.tools_used == []
    assert manifest.cli_aliases == []
