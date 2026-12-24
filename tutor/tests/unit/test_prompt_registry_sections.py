"""Byte-exact section parsing for merged prompt files."""

from __future__ import annotations

import pathlib

import pytest

from tm.infra.prompt_registry import PromptRegistry


def _merged(sections: list[tuple[str, str]], *, header: str = "demo") -> str:
    text = f"<!-- {header} -->\n\n"
    for index, (name, body) in enumerate(sections):
        last = index == len(sections) - 1
        text += f"<!-- prompt: {name} -->\n" + body + ("\n" if last else "\n\n")
    return text


@pytest.mark.parametrize(
    ("body", "label"),
    [
        ("没有结尾换行", "no trailing newline"),
        ("有结尾换行\n", "trailing newline"),
        ("", "empty section"),
        ("第一段\n\n\n第二段\n\n", "blank lines inside and at the end"),
        ("\n", "only a newline"),
        ("\n\n", "only blank lines"),
    ],
)
def test_section_round_trip_preserves_original_bytes(
    tmp_path: pathlib.Path, body: str, label: str
) -> None:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "demo.md").write_text(
        _merged([("first", body), ("last", body)]), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.get("demo/first") == body, label
    assert registry.get("demo/last") == body, label


def test_section_round_trip_for_all_positions(tmp_path: pathlib.Path) -> None:
    sections = [
        ("a", "甲"),
        ("b", "乙\n"),
        ("c", ""),
        ("d", "丁\n\n戊\n\n"),
        ("e", "末"),
    ]
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "demo.md").write_text(
        _merged(sections), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    for name, body in sections:
        assert registry.get(f"demo/{name}") == body, name


def test_single_file_wins_over_the_merged_section(tmp_path: pathlib.Path) -> None:
    prompts = tmp_path / "prompts"
    (prompts / "demo").mkdir(parents=True)
    (prompts / "demo.md").write_text(
        _merged([("line", "合并节")]), encoding="utf-8")
    (prompts / "demo" / "line.md").write_text("独占文件", encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.get("demo/line") == "独占文件"
    assert registry.where("demo/line") == str(prompts / "demo" / "line.md")


def test_where_reports_file_and_section(tmp_path: pathlib.Path) -> None:
    (tmp_path / "prompts").mkdir()
    path = tmp_path / "prompts" / "demo.md"
    path.write_text(_merged([("line", "正文")]), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.path("demo/line") == str(path)
    assert registry.where("demo/line") == f"{path}#line"


def test_merged_section_cache_picks_up_an_edit(tmp_path: pathlib.Path) -> None:
    (tmp_path / "prompts").mkdir()
    path = tmp_path / "prompts" / "demo.md"
    path.write_text(_merged([("line", "第一版")]), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.get("demo/line") == "第一版"
    path.write_text(_merged([("line", "第二版，更长")]), encoding="utf-8")
    assert registry.get("demo/line") == "第二版，更长"


def test_missing_section_is_oserror_and_maybe_returns_default(
    tmp_path: pathlib.Path,
) -> None:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "demo.md").write_text(
        _merged([("line", "正文")]), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert not registry.exists("demo/nope")
    assert registry.maybe("demo/nope", "兜底") == "兜底"
    with pytest.raises(OSError):
        registry.get("demo/nope")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("action_templates", "action_templates.md"),
    ],
)
def test_single_source_names_resolve_to_their_standalone_file(
    name: str, expected: str
) -> None:
    runtime = pathlib.Path(__file__).resolve().parents[2] / "plugin" / "runtime"
    prompts = runtime / "prompts"
    actual = PromptRegistry(runtime).where(name)
    assert actual == str(prompts / expected)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("action_templates", "action_templates.md"),
        ("action_templates.md", "action_templates.md"),
    ],
)
def test_missing_single_source_names_keep_their_standalone_path(
    tmp_path: pathlib.Path, name: str, expected: str
) -> None:
    """A missing standalone file must not be reported as a section of ``<dir>.md``."""
    (tmp_path / "prompts").mkdir()
    registry = PromptRegistry(tmp_path)
    path = str(tmp_path / "prompts" / expected)
    assert registry.path(name) == path
    assert registry.where(name) == path
    assert not registry.exists(name)


@pytest.mark.parametrize("name", ["demo/standalone", "demodir/general"])
def test_standalone_name_is_not_shadowed_by_an_unrelated_merged_file(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """``<dir>.md`` may exist without defining a standalone name (there are no real ones; use stand-ins)."""
    monkeypatch.setattr(PromptRegistry, "STANDALONE_PREFIXES", ("demo/standalone", "demodir/"))
    prompts = tmp_path / "prompts"
    directory = name.split("/", 1)[0]
    (prompts / directory).mkdir(parents=True)
    (prompts / f"{directory}.md").write_text(
        _merged([("some_other_section", "无关正文")]), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.where(name) == str(prompts / f"{name}.md")


def test_missing_section_reports_the_existing_merged_file(tmp_path: pathlib.Path) -> None:
    (tmp_path / "prompts").mkdir()
    merged = tmp_path / "prompts" / "demo.md"
    merged.write_text(_merged([("line", "正文")]), encoding="utf-8")
    registry = PromptRegistry(tmp_path)
    assert registry.where("demo/nope") == f"{merged}#nope"


def test_no_logical_name_is_both_a_standalone_file_and_a_merged_section() -> None:
    """Every logical name has exactly one physical source: a file or a merged section."""
    runtime = pathlib.Path(__file__).resolve().parents[2] / "plugin" / "runtime"
    prompts = runtime / "prompts"
    registry = PromptRegistry(runtime)

    merged_files = set()
    section_names = set()
    for path in prompts.glob("*.md"):
        sections = registry._read_sections(str(path))
        if not sections:
            continue
        merged_files.add(path.name)
        section_names.update(f"{path.stem}/{section}" for section in sections)

    standalone_names = set()
    for path in prompts.rglob("*.md"):
        relative = path.relative_to(prompts)
        if path.parent == prompts and path.name in merged_files:
            continue
        standalone_names.add(relative.with_suffix("").as_posix())

    duplicates = standalone_names & section_names
    assert duplicates == set(), f"logical names with two sources: {sorted(duplicates)}"
