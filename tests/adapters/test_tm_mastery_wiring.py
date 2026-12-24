"""The two host wiring points required for tm_mastery."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
from pathlib import Path
import tomllib

from deeptutor.adapters.tm_service.capability import TmMasteryCapability
from deeptutor.core.capability_protocol import TurnCapability
from deeptutor.runtime.registry.capability_registry import get_capability_registry
from deeptutor.services.session._turn_runtime_shared import (
    _MASTERY_AGENTIC_ACTIONS,
    _mastery_loop_managed,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EXECUTOR = _REPO_ROOT / "deeptutor/services/session/turns/executor.py"


def _register_tm_mastery(monkeypatch):
    def load_group(_group, coerce, **_kwargs):
        value = coerce("tm_mastery", TmMasteryCapability)
        return [value] if value is not None else []

    monkeypatch.setattr(
        "deeptutor.runtime.registry.capability_registry.load_entry_point_group",
        load_group,
    )


def test_tm_mastery_holds_a_mastery_path_lease():
    assert "tm_mastery" in _MASTERY_AGENTIC_ACTIONS
    assert _mastery_loop_managed("mastery_path", "tm_mastery") is True


def test_tm_mastery_is_exempt_from_workspace_context_wrapping():
    tree = ast.parse(_EXECUTOR.read_text(encoding="utf-8"))
    workspace_exemptions: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        if not any(isinstance(op, ast.NotIn) for op in node.ops):
            continue
        for comparator in node.comparators:
            if not isinstance(comparator, ast.Set):
                continue
            values = {
                element.value
                for element in comparator.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            }
            if "mastery_path" in values:
                workspace_exemptions = values
                break
    assert workspace_exemptions, "workspace-context exemption set was not found"
    assert "tm_mastery" in workspace_exemptions
    assert "mastery_path" in workspace_exemptions


class TestEntryPointResolution:
    def test_entry_point_target_resolves_to_the_real_capability_class(self):
        with (_REPO_ROOT / "pyproject.toml").open("rb") as project_file:
            project = tomllib.load(project_file)
        target = project["project"]["entry-points"]["deeptutor.extensions"]["tm_mastery"]
        module_name, class_name = target.split(":")
        module = __import__(module_name, fromlist=[class_name])
        loaded = getattr(module, class_name)
        assert loaded is TmMasteryCapability
        assert issubclass(loaded, TurnCapability)

    def test_host_registry_resolves_both_mastery_capabilities(self, monkeypatch):
        _register_tm_mastery(monkeypatch)
        registry = get_capability_registry()
        registry.load_plugins()
        tm_mastery = registry.get("tm_mastery")
        mastery_path = registry.get("mastery_path")
        assert isinstance(tm_mastery, TmMasteryCapability)
        assert isinstance(tm_mastery, TurnCapability)
        assert mastery_path is not None
        assert mastery_path.manifest.name == "mastery_path"
        assert not isinstance(mastery_path, TmMasteryCapability)

    def test_unknown_extension_is_not_declared(self):
        with (_REPO_ROOT / "pyproject.toml").open("rb") as project_file:
            project = tomllib.load(project_file)
        extensions = project["project"]["entry-points"]["deeptutor.extensions"]
        assert "missing_entry_point_that_does_not_exist" not in extensions
