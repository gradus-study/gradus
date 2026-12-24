# MIT-licensed project file (not derived from DeepTutor sources).
"""The composer ask-hint feature is gone: no services, routes or task kinds.
"""

from __future__ import annotations

import importlib.util


def test_hint_services_are_not_importable() -> None:
    for module in (
        "deeptutor.services.chat_hints",
        "deeptutor.services.mastery_hints",
    ):
        assert importlib.util.find_spec(module) is None, module


def test_hint_task_kinds_are_retired() -> None:
    from deeptutor.services.model_selection.tasks import TASK_KINDS, TaskKind

    assert not any("ask_hint" in str(kind) for kind in TaskKind)
    assert not any("ask_hint" in str(spec.kind) for spec in TASK_KINDS)


def test_ask_hint_routes_are_not_registered() -> None:
    from deeptutor.api.routers import mastery_path, sessions

    for router in (sessions.router, mastery_path.router):
        paths = [getattr(route, "path", "") for route in router.routes]
        assert not [path for path in paths if path.endswith("/ask-hint")]


def test_module_manifests_no_longer_ship_hint_services() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    text = (root / "deeptutor/modules/manifests/mastery.json").read_text(encoding="utf-8")
    assert "hints.py" not in text
