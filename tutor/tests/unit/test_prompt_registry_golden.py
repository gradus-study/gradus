"""Prompt-registry byte-for-byte goldens.

The fixtures under ``tests/fixtures/prompt_golden`` were produced from the pre-refactor
baseline ``origin/dev`` at ``365e6d5c76193c4428aa4c3ee462fa9858ab1ddf`` with fixed inputs;
every case here re-builds the same model-facing text through the production code and compares
bytes.
"""

from __future__ import annotations

import pathlib

import pytest

import prompt_golden_cases
from prompt_layout import PromptLayout
from tm.infra.prompt_registry import PromptRegistry

FIXTURES = pathlib.Path(__file__).resolve().parents[1] / "fixtures" / "prompt_golden"
CASES = prompt_golden_cases.collect()

@pytest.mark.parametrize("name", sorted(CASES))
def test_composed_prompt_matches_baseline_golden(name: str) -> None:
    path = FIXTURES / prompt_golden_cases.fixture_filename(name)
    assert path.is_file(), f"missing golden fixture for {name}: {path}"
    assert CASES[name] == path.read_text(encoding="utf-8")


def test_fixture_directory_has_no_orphans() -> None:
    expected = {
        prompt_golden_cases.fixture_filename(name)
        for name in CASES
    }
    actual = {path.name for path in FIXTURES.glob("*.txt")}
    assert actual == expected


def test_every_prompt_asset_is_read_by_a_golden_case(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: set[str] = set()
    original = PromptRegistry.get

    def recording_get(self: PromptRegistry, name: str) -> str:
        seen.add(name[:-3] if name.endswith(".md") else name)
        return original(self, name)

    monkeypatch.setattr(PromptRegistry, "get", recording_get)
    prompt_golden_cases.collect()

    registry = PromptRegistry()
    assets = PromptLayout.logical_names(registry.prompts_dir)
    assert len(assets) == 65
    assert assets <= seen, "prompt assets without a golden read: %s" % sorted(assets - seen)


def test_every_prompt_asset_is_readable_through_the_registry() -> None:
    registry = PromptRegistry()
    names = sorted(PromptLayout.logical_names(registry.prompts_dir))
    assert names, f"no prompt assets under {registry.prompts_dir}"
    # Every prompt is a file; the inventory records the same total.
    assert len(names) == 65, f"expected 65 prompt assets, found {len(names)}"
    for name in names:
        assert registry.exists(name)
        text = registry.get(name)
        assert text.strip(), name
        # The second read is served from the registry cache (same object, no file I/O by design).
        assert registry.get(name) is registry.get(name)


def test_registry_cache_picks_up_an_edited_file(tmp_path: pathlib.Path) -> None:
    prompts = tmp_path / "prompts" / "demo"
    prompts.mkdir(parents=True)
    asset = prompts / "line.md"
    asset.write_text("第一版\n", encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.get("demo/line") == "第一版\n"
    asset.write_text("第二版，更长\n", encoding="utf-8")
    assert registry.get("demo/line") == "第二版，更长\n"


def test_render_formats_placeholders_and_keeps_other_braces(tmp_path: pathlib.Path) -> None:
    prompts = tmp_path / "prompts" / "demo"
    prompts.mkdir(parents=True)
    (prompts / "template.md").write_text(
        '第 {i} 条：{name}；阈值 {ratio:g}；JSON {"types": [...], "query": "..."}\n',
        encoding="utf-8",
    )
    registry = PromptRegistry(tmp_path)
    assert registry.render(
        "demo/template", i=3, name="示例", ratio=0.5,
    ) == '第 3 条：示例；阈值 0.5；JSON {"types": [...], "query": "..."}\n'


def test_render_rejects_an_unknown_placeholder(tmp_path: pathlib.Path) -> None:
    prompts = tmp_path / "prompts" / "demo"
    prompts.mkdir(parents=True)
    (prompts / "template.md").write_text("需要 {missing}", encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    with pytest.raises(KeyError, match="missing"):
        registry.render("demo/template")


def test_prompt_names_cannot_escape_the_prompts_directory() -> None:
    registry = PromptRegistry()
    with pytest.raises(ValueError):
        registry.path("../outside")
    with pytest.raises(ValueError):
        registry.path("/etc/hosts")
    with pytest.raises(ValueError):
        registry.get("")
