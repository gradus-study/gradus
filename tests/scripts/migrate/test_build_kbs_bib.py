"""build_kbs keeps published ``bib`` records and ignores them in drift detection."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import shutil

from deeptutor.services.rag import book_meta_publish as bp
from scripts.migrate import build_kbs

from .test_build_kbs import _build, _kb_base, _plan, _two_md


def _merged():
    cell = lambda v: {"value": v, "source": "cip", "confidence": "high"}  # noqa: E731
    return {"source_path": "s/a.md", "sha256": "x" * 64, "kind": "book", "kb": "kb_papers_a", "discipline": "medicine",
            "display_label": "Alpha", "fields": {"title": cell("Alpha"), "language": cell("en")}}


def _publish_a(tmp_path):
    return bp.publish(_kb_base(tmp_path), {("kb_papers_a", "a.md"): _merged()})


def test_publish_then_build_reports_no_drift(tmp_path):
    docs = _two_md(tmp_path)
    plan = _plan(tmp_path, docs)
    assert _build(tmp_path, plan)["kbs"]["kb_papers_a"]["status"] == "built"
    assert _publish_a(tmp_path)["written"] == 1
    entry = _build(tmp_path, plan)["kbs"]["kb_papers_a"]
    assert entry["status"] == "unchanged", entry


def test_rebuild_keeps_bib_for_surviving_document_keys_only(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    bp.publish(_kb_base(tmp_path), {("kb_papers_a", "a.md"): _merged(), ("kb_papers_a", "b.md"): _merged()})
    meta_path = _kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json"
    assert "bib" in json.loads(meta_path.read_text(encoding="utf-8"))["b.md"]
    entry = _build(tmp_path, _plan(tmp_path, docs[:1]), rebuild=True, prune=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "rebuilt", entry
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert set(meta) == {"a.md"} and meta["a.md"]["bib"]["title"] == "Alpha"


def test_helpers_strip_and_carry_bib_and_digest():
    meta = {"a": {"x": 1, "sha256": "a" * 64, "bib": {"t": 1}}, "b": "odd"}
    assert build_kbs._without_bib(meta) == {"a": {"x": 1}, "b": "odd"}
    expected = {"a": {"x": 1}, "c": {"x": 2}}
    assert build_kbs._keep_bib(expected, meta) == {
        "a": {"x": 1, "sha256": "a" * 64, "bib": {"t": 1}},
        "c": {"x": 2},
    }
    assert build_kbs._keep_bib({"a": {}}, None) == {"a": {}}


def test_rebuild_keeps_admin_labels_without_reporting_drift(tmp_path, monkeypatch):
    async def initialize(*, kb_name, source_files, base_dir, rag_provider):
        raw = Path(base_dir) / kb_name / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for source in source_files:
            shutil.copy2(source, raw / Path(source).name)

    async def process_documents(self):
        return True

    # Exercise the real metadata rebuild and drift checks without starting indexing workers.
    monkeypatch.setattr("deeptutor.knowledge.initializer.initialize_knowledge_base", initialize)
    monkeypatch.setattr(
        "deeptutor.knowledge.initializer.KnowledgeBaseInitializer.process_documents",
        process_documents,
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.index_probe.latest_ready_provider_version",
        lambda *_args: "synthetic",
    )
    monkeypatch.setattr(build_kbs, "_complete_reindex", lambda *_args: None)
    monkeypatch.setattr(
        build_kbs,
        "_index_stats",
        lambda _kb_dir: {"chunk_count": 2, "page_count": 2, "signatures": {}, "page_counts": {}},
    )
    docs = _two_md(tmp_path)
    plan = _plan(tmp_path, docs)
    assert _build(tmp_path, plan)["kbs"]["kb_papers_a"]["status"] == "built"
    meta_path = _kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    pairs = [{"main": "math", "fine": "probability"}, {"main": "physics", "fine": "noise"}]
    meta["a.md"]["also_labels"] = pairs
    meta["b.md"]["also_labels"] = [{"main": "cs", "fine": "algorithms"}]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert _build(tmp_path, plan)["kbs"]["kb_papers_a"]["status"] == "unchanged"
    entry = _build(tmp_path, _plan(tmp_path, docs[:1]), rebuild=True, prune=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "rebuilt", entry
    rebuilt = json.loads(meta_path.read_text(encoding="utf-8"))
    assert set(rebuilt) == {"a.md"}
    assert rebuilt["a.md"]["also_labels"] == pairs
    assert _build(tmp_path, plan)["kbs"]["kb_papers_a"]["status"] == "unchanged"
