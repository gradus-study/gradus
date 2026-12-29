"""The required prompt files are checked at startup."""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import sys

from prompt_layout import PromptLayout
import pytest

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(PLUGIN) not in sys.path:
    sys.path.insert(0, str(PLUGIN))

from service.tm_service.app import create_app  # noqa: E402
from service.tm_service.config import ServiceConfig  # noqa: E402
from tm.infra.prompt_registry import PromptRegistry  # noqa: E402
from tm.services.required_prompts import (  # noqa: E402
    RequiredPrompts,
    RequiredPromptsMissing,
)


def _runtime_copy(tmp_path: Path) -> Path:
    runtime = tmp_path / "runtime"
    shutil.copytree(PLUGIN / "runtime", runtime)
    return runtime


def _remove_section(path: Path, section: str) -> None:
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"<!-- prompt: " + re.escape(section) + r" -->\n.*?(?=<!-- prompt: |\Z)", re.S)
    updated = pattern.sub("", text, count=1)
    assert updated != text, section
    path.write_text(updated, encoding="utf-8")


def test_create_app_refuses_when_runtime_dir_has_no_prompts(tmp_path: Path) -> None:
    config = ServiceConfig.from_env(
        {
            "TM_SERVICE_TOKEN": "test-required-prompts-token",
            "TM_RUNTIME_DIR": str(tmp_path),
        }
    )
    with pytest.raises(RuntimeError) as caught:
        create_app(config)
    message = str(caught.value)
    assert str(tmp_path / "prompts" / "dialogue" / "writer" / "core.md") in message


def test_normal_runtime_dir_has_every_required_prompt() -> None:
    prompts = RequiredPrompts(PLUGIN / "runtime")
    assert prompts.missing() == []
    prompts.check()


def test_inventory_covers_every_prompt_asset() -> None:
    prompts = RequiredPrompts(PLUGIN / "runtime")
    names = set(prompts.inventory_names())
    assert len(names) == 60
    prompt_assets = PromptLayout.logical_names(PLUGIN / "runtime" / "prompts")
    assert len(prompt_assets) == 60
    assert names == prompt_assets


@pytest.mark.parametrize(
    "relative",
    [
        "prompts/dialogue/planner/core.md",
        "prompts/dialogue/planner/wiki/index.md",
        "prompts/dialogue/planner/wiki/A1-first-contact.md",
        "prompts/dialogue/writer/core.md",
        "prompts/dialogue/writer/voice/default.md",
        "prompts/dialogue/planner/runtime/json_mode.md",
        "prompts/dialogue/planner/handoff.md",
        "prompts/dialogue/planner/runtime/json_handoff.md",
    ],
)
def test_missing_standalone_asset_reports_its_own_path(
    tmp_path: Path, relative: str
) -> None:
    runtime = _runtime_copy(tmp_path)
    asset = runtime / relative
    asset.unlink()
    missing = RequiredPrompts(runtime).missing()
    assert str(asset) in missing
    assert not any("skeleton.md#" in path for path in missing)
    assert not any("discipline.md#" in path for path in missing)


@pytest.mark.parametrize("contents", [None, ""])
def test_startup_check_rejects_a_missing_or_empty_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contents: str | None
) -> None:
    inventory = tmp_path / "INVENTORY.md"
    if contents is not None:
        inventory.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(RequiredPrompts, "INVENTORY_PATH", str(inventory))

    with pytest.raises(RequiredPromptsMissing) as caught:
        RequiredPrompts(PLUGIN / "runtime").check()
    assert str(inventory) in str(caught.value)


def test_startup_check_names_a_missing_section(tmp_path: Path) -> None:
    runtime = _runtime_copy(tmp_path)
    merged = runtime / "prompts" / "notation.md"
    _remove_section(merged, "recap_header")
    with pytest.raises(RequiredPromptsMissing) as caught:
        RequiredPrompts(runtime).check()
    assert str(merged) + "#recap_header" in str(caught.value)


def test_create_app_refuses_when_one_section_is_missing(tmp_path: Path) -> None:
    runtime = _runtime_copy(tmp_path)
    merged = runtime / "prompts" / "notation.md"
    _remove_section(merged, "recap_header")
    config = ServiceConfig.from_env(
        {
            "TM_SERVICE_TOKEN": "test-required-prompts-token",
            "TM_RUNTIME_DIR": str(runtime),
        }
    )
    with pytest.raises(RuntimeError) as caught:
        create_app(config)
    assert str(merged) + "#recap_header" in str(caught.value)


def test_create_app_refuses_an_empty_prompt(tmp_path: Path) -> None:
    runtime = _runtime_copy(tmp_path)
    core = runtime / "prompts" / "dialogue" / "planner" / "core.md"
    core.write_text("", encoding="utf-8")
    config = ServiceConfig.from_env(
        {"TM_SERVICE_TOKEN": "test-required-prompts-token", "TM_RUNTIME_DIR": str(runtime)}
    )

    with pytest.raises(RuntimeError) as caught:
        create_app(config)
    assert str(core) in str(caught.value)


def test_startup_check_lists_every_missing_path(tmp_path: Path) -> None:
    registry = PromptRegistry(tmp_path)
    with pytest.raises(RequiredPromptsMissing) as caught:
        RequiredPrompts(tmp_path).check()
    for name in ("dialogue/planner/core", "notation/recap_header"):
        assert registry.where(name) in str(caught.value)
