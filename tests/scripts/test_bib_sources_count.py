"""Read-only bib source counts over synthetic ``doc_meta.json`` files."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys


def _load_audit_module():
    module_path = Path(__file__).resolve().parents[2] / "scripts" / "audit" / "bib_sources_count.py"
    module_name = "bib_sources_count_under_test"
    sys.modules.pop(module_name, None)
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _write_kb(root: Path, name: str, entries: dict) -> Path:
    kb = root / name
    kb.mkdir(parents=True)
    (kb / "doc_meta.json").write_text(json.dumps(entries), encoding="utf-8")
    return kb


def test_counts_only_the_four_bib_facts(tmp_path, capsys) -> None:
    module = _load_audit_module()
    roots = tmp_path / "knowledge_bases"
    _write_kb(
        roots,
        "one",
        {
            "a.pdf": {"bib": {"title": "Synthetic A", "sources": {"title": "user"}}},
            "b.pdf": {"bib": {"title": "Synthetic B"}},
            "c.pdf": {"bib": {"sources": {}}},
            "d.pdf": {"tags": []},
            "e.pdf": {"bib": None},
        },
    )
    _write_kb(
        roots,
        "two",
        {
            "f.pdf": {"bib": {"sources": {"title": "generated", "authors": "user"}}},
            "g.pdf": {"bib": {"sources": {"title": "generated"}}},
        },
    )

    before = {
        path: path.read_bytes()
        for path in roots.rglob("doc_meta.json")
    }
    code = module.BibSourcesAudit([roots]).main([str(roots)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "entries: 7",
        "entries_with_bib: 5",
        "entries_with_bib_without_sources: 1",
        "entries_with_user_source: 2",
    ]
    assert "Synthetic" not in captured.out
    assert "a.pdf" not in captured.out
    assert {path: path.read_bytes() for path in before} == before


def test_accepts_one_doc_meta_file_directly(tmp_path, capsys) -> None:
    module = _load_audit_module()
    kb = _write_kb(tmp_path / "knowledge_bases", "one", {"a.pdf": {"bib": {}}})
    meta = kb / "doc_meta.json"

    assert module.BibSourcesAudit([meta]).main([str(meta)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "entries: 1",
        "entries_with_bib: 1",
        "entries_with_bib_without_sources: 1",
        "entries_with_user_source: 0",
    ]


def test_main_uses_paths_parsed_from_argv(tmp_path, capsys) -> None:
    module = _load_audit_module()
    kb = _write_kb(
        tmp_path / "knowledge_bases",
        "from-argv",
        {
            "a.pdf": {"bib": {"sources": {"title": "user"}}},
            "b.pdf": {"bib": {"title": "Synthetic B"}},
            "c.pdf": {"bib": {"sources": {"title": "generated"}}},
            "d.pdf": {"tags": []},
        },
    )

    code = module.BibSourcesAudit([]).main([str(kb)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "entries: 4",
        "entries_with_bib: 3",
        "entries_with_bib_without_sources: 1",
        "entries_with_user_source: 1",
    ]
