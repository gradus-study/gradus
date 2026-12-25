"""Every service reads prompts from ``valves.runtime_dir``.

Each test copies the packaged ``plugin/runtime`` tree, appends a unique marker to every prompt
file, and then drives the public service APIs with ``valves.runtime_dir`` pointing at the copy.
A service that still reads the packaged default silently would return text without the marker.
"""

from __future__ import annotations

import json
import pathlib
import shutil
from types import SimpleNamespace
from typing import Any

import pytest

import teaching_pipe
from prompt_layout import PromptLayout
from tm.infra.prompt_registry import PromptRegistry
from tm.services import (
    discipline,
    notation,
    practice,
    conversation_context,
)

PLUGIN = pathlib.Path(teaching_pipe.__file__).resolve().parent
PACKAGED_RUNTIME = PLUGIN / "runtime"
MARKER = "\n\n<<CUSTOM-RUNTIME-MARKER>>\n"


class _Valves(SimpleNamespace):
    pass


@pytest.fixture()
def custom_runtime(tmp_path: pathlib.Path) -> pathlib.Path:
    target = tmp_path / "runtime"
    shutil.copytree(PACKAGED_RUNTIME, target, symlinks=True)
    PromptLayout.mark_tree(target, MARKER)
    for path in (target / "prompts").rglob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(
            json.dumps(_mark_json_values(data), ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def _mark_json_values(value: Any) -> Any:
    """Append the marker to every JSON string value while keeping the document valid."""
    if isinstance(value, str):
        return value + MARKER
    if isinstance(value, dict):
        return {key: _mark_json_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mark_json_values(item) for item in value]
    return value


def _owner(runtime: pathlib.Path) -> SimpleNamespace:
    return SimpleNamespace(
        valves=_Valves(runtime_dir=str(runtime)),
        _log=lambda *args, **kwargs: None,
    )


def _contains_marker(value: Any) -> bool:
    def walk(node: Any) -> bool:
        if isinstance(node, str):
            return MARKER in node
        if isinstance(node, dict):
            return any(walk(item) for item in node.values())
        if isinstance(node, (list, tuple)):
            return any(walk(item) for item in node)
        return False

    return walk(value)


def test_the_discipline_registry_resolves_the_custom_runtime_dir(custom_runtime: pathlib.Path) -> None:
    class DisciplineOwner(SimpleNamespace):
        DISC_ALIASES: dict = {}
        DISC_SUBS: tuple = ()

    discipline_owner = DisciplineOwner(
        valves=_Valves(runtime_dir=str(custom_runtime)),
        _log=lambda *args, **kwargs: None,
    )
    registry = discipline.DisciplineResolver(discipline_owner)._prompts()
    assert pathlib.Path(registry.prompts_dir) == custom_runtime / "prompts"


def test_every_prompt_asset_is_read_from_the_custom_runtime(custom_runtime: pathlib.Path) -> None:
    root = custom_runtime / "prompts"
    names = sorted(PromptLayout.logical_names(root))
    assert len(names) == 65
    registry = PromptRegistry(custom_runtime)
    for name in names:
        text = registry.get(name)
        if name.endswith(".json"):
            assert MARKER.strip() in text, name
        else:
            assert MARKER in text, name


def test_each_service_output_carries_the_custom_runtime_marker(custom_runtime: pathlib.Path) -> None:
    runtime = str(custom_runtime)
    owner = _owner(custom_runtime)

    outputs = {
        "conversation_context/context": conversation_context.ConversationContext.render(
            [{"student": "特征值是什么？", "teacher": "先看定义。"}], runtime_dir=runtime),
        "practice/requirements": practice.PracticeCardPlanner._requirements(
            "practice", "特征值", "choice", runtime_dir=runtime),
        "notation/table": notation.NotationConvention(runtime).prompt("math"),
    }

    for label, value in outputs.items():
        assert _contains_marker(value), label


def test_registry_uses_tm_runtime_dir_when_no_explicit_dir(
    monkeypatch: pytest.MonkeyPatch, custom_runtime: pathlib.Path
) -> None:
    monkeypatch.setenv(PromptRegistry.RUNTIME_ENV, str(custom_runtime))
    registry = PromptRegistry()
    assert pathlib.Path(registry.prompts_dir) == custom_runtime / "prompts"
    assert MARKER in registry.get("notation/recap_header")


def test_practice_writer_note_prefers_the_custom_runtime(custom_runtime: pathlib.Path) -> None:
    contract: dict[str, Any] = {}
    assert practice.PracticeCardPlanner.forbid_inline_questions(
        "practice", contract, runtime_dir=str(custom_runtime))
    assert MARKER in contract["practice_card_note"]


def test_practice_writer_note_falls_back_when_the_runtime_has_no_prompts(
    tmp_path: pathlib.Path,
) -> None:
    contract: dict[str, Any] = {}
    assert practice.PracticeCardPlanner.forbid_inline_questions(
        "practice", contract, runtime_dir=str(tmp_path))
    assert contract["practice_card_note"] == practice.PracticeCardPlanner.WRITER_NOTE
