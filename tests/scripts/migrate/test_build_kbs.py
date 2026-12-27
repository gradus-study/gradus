"""Library builder: dry-run, refusal, idempotence, rebuild, kb_config, docx policy (synthetic data)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
import shutil
import time

import pytest

from deeptutor.runtime.home import get_runtime_data_root
from scripts.migrate import build_kbs

from .conftest import owui, write


def _doc(raw_name, sha, source_path, kind="md", tags=()):
    return {
        "source_path": source_path,
        "raw_name": raw_name,
        "sha256": sha,
        "kind": kind,
        "upload_refs": [{"kb": "KB-X", "file_id": f"id-{raw_name}", "filename": raw_name}],
        "tags": list(tags),
        "discipline": "medicine",
        "source_kind": "note",
    }


def _plan(tmp_path, docs, kb="kb_papers_a", weights=None):
    payload = {
        "schema": "kb_plan",
        "version": 1,
        "kbs": {kb: {"display_name": "文献库", "purpose": "literature", "tag_weights": weights or {}, "documents": docs}},
        "excluded": [],
        "unresolved": [],
    }
    return write(tmp_path / "plan.json", json.dumps(payload, ensure_ascii=False))


def _build(tmp_path, plan, **kwargs):
    return build_kbs.build(plan, source_root=tmp_path / "src", home=tmp_path / "home", cache_root=tmp_path / "cache", **kwargs)


def _kb_base(tmp_path):
    return get_runtime_data_root(tmp_path / "home") / "knowledge_bases"


def _two_md(tmp_path):
    src = tmp_path / "src"
    a = owui(src, "fa", "a.md", "SYNTH alpha text about gradients\n")
    b = owui(src, "fb", "b.md", "SYNTH beta text about oscillators\n")
    return [_doc("a.md", a, "owui_uploads/fa_a.md", tags=["笔记"]), _doc("b.md", b, "owui_uploads/fb_b.md")]


def test_dry_run_writes_nothing(tmp_path):
    plan = _plan(tmp_path, _two_md(tmp_path))
    result = _build(tmp_path, plan, dry_run=True)
    assert result["kbs"]["kb_papers_a"]["status"] == "dry_run"
    assert result["kbs"]["kb_papers_a"]["doc_count"] == 2
    assert not _kb_base(tmp_path).exists()
    assert not (tmp_path / "cache").exists()


def test_dry_run_reports_missing_source_and_cache(tmp_path):
    src = tmp_path / "src"
    from .conftest import pdf_bytes, sha

    data = pdf_bytes("dry")
    write(src / "staged/local_pdf/d.pdf", data)
    plan = _plan(
        tmp_path,
        [_doc("d.pdf", sha(data), "staged/local_pdf/d.pdf", "pdf"), _doc("gone.md", "0" * 64, "owui_uploads/gone.md")],
    )
    entry = _build(tmp_path, plan, dry_run=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "refused"
    reasons = {m["raw_name"]: m["reason"] for m in entry["missing"]}
    assert "parse-cache" in reasons["d.pdf"] and "not found" in reasons["gone.md"]
    assert not _kb_base(tmp_path).exists()


def test_source_sha_mismatch_refuses(tmp_path):
    from .conftest import pdf_bytes

    write(tmp_path / "src/staged/local_pdf/d.pdf", pdf_bytes("mismatch"))
    plan = _plan(tmp_path, [_doc("d.pdf", "ab" * 32, "staged/local_pdf/d.pdf", "pdf")])
    entry = _build(tmp_path, plan)["kbs"]["kb_papers_a"]
    assert entry["status"] == "refused" and "sha256" in entry["missing"][0]["reason"]


def test_build_sets_kb_config_raw_names_and_doc_meta(tmp_path):
    plan = _plan(tmp_path, _two_md(tmp_path), weights={"笔记": 0.7})
    entry = _build(tmp_path, plan)["kbs"]["kb_papers_a"]
    assert entry["status"] == "built"
    kb_dir = _kb_base(tmp_path) / "kb_papers_a"
    assert sorted(p.name for p in (kb_dir / "raw").iterdir()) == ["a.md", "b.md"]
    config = json.loads((_kb_base(tmp_path) / "kb_config.json").read_text(encoding="utf-8"))["knowledge_bases"]["kb_papers_a"]
    assert config["purpose"] == "literature" and config["parse_policy"] == "cache_only"
    assert config["tag_weights"] == {"笔记": 0.7} and config["display_name"] == "文献库"
    assert config["rag_provider"] == "library_search"
    meta = json.loads((kb_dir / "doc_meta.json").read_text(encoding="utf-8"))
    assert meta["a.md"]["tags"] == ["笔记"] and meta["b.md"]["source_kind"] == "note"
    report = json.loads(Path(entry["report_path"]).read_text(encoding="utf-8"))
    assert report["doc_count"] == 2 and report["chunk_count"] >= 2
    assert not (tmp_path / "home" / "data" / build_kbs.WORK_DIRNAME / "kb_papers_a").exists()


def test_build_and_rebuild_keep_the_fine_discipline_label(tmp_path):
    docs = _two_md(tmp_path)
    docs[0]["fine_discipline"] = "analysis"
    plan = _plan(tmp_path, docs)
    assert _build(tmp_path, plan)["kbs"]["kb_papers_a"]["status"] == "built"
    meta_path = _kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["a.md"]["fine_discipline"] == "analysis"
    # The plan carries the label, so the same plan is neither drifted nor a reason to rebuild.
    assert _build(tmp_path, plan)["kbs"]["kb_papers_a"]["status"] == "unchanged"
    entry = _build(tmp_path, plan, rebuild=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "rebuilt", entry
    assert json.loads(meta_path.read_text(encoding="utf-8"))["a.md"]["fine_discipline"] == "analysis"


def test_build_seeds_page_counts_from_the_index(tmp_path, monkeypatch):
    data = "SYNTH alpha text\n"
    sha = owui(tmp_path / "src", "fa", "a.md", data)
    plan = _plan(tmp_path, [_doc("a.md", sha, "owui_uploads/fa_a.md")])
    kb = json.loads(plan.read_text(encoding="utf-8"))["kbs"]["kb_papers_a"]

    async def fake_initialize(*, kb_name, source_files, base_dir, rag_provider):
        raw = Path(base_dir) / kb_name / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for source in source_files:
            shutil.copy2(source, raw / Path(source).name)

    monkeypatch.setattr(
        "deeptutor.knowledge.initializer.initialize_knowledge_base", fake_initialize
    )
    monkeypatch.setattr(
        build_kbs,
        "_index_stats",
        lambda _kb_dir: {
            "chunk_count": 1,
            "page_count": 1,
            "signatures": {},
            "page_counts": {"a.md": 7},
        },
    )

    entry = build_kbs._build_one(
        "kb_papers_a",
        kb,
        source_root=tmp_path / "src",
        kb_base=_kb_base(tmp_path),
        home=tmp_path / "home",
        existed=False,
        prune=[],
        engines={},
        warnings=build_kbs._WarningCapture(),
        started=time.monotonic(),
    )

    assert entry["status"] == "built"
    meta = json.loads(
        (_kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json").read_text(encoding="utf-8")
    )
    assert meta["a.md"]["bib"]["page_count"] == 7


def test_build_replaces_a_page_count_when_the_planned_digest_changed(tmp_path, monkeypatch):
    data = "SYNTH alpha text\n"
    sha = owui(tmp_path / "src", "fa", "a.md", data)
    plan = _plan(tmp_path, [_doc("a.md", sha, "owui_uploads/fa_a.md")])
    kb = json.loads(plan.read_text(encoding="utf-8"))["kbs"]["kb_papers_a"]
    kb_dir = _kb_base(tmp_path) / "kb_papers_a"
    write(
        kb_dir / "doc_meta.json",
        json.dumps(
            {
                "a.md": {
                    "tags": [],
                    "bib": {
                        "status": "final",
                        "title": "Synthetic Title",
                        "sha256": "0" * 64,
                        "page_count": 99,
                    },
                }
            }
        ),
    )

    async def fake_initialize(*, kb_name, source_files, base_dir, rag_provider):
        raw = Path(base_dir) / kb_name / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for source in source_files:
            shutil.copy2(source, raw / Path(source).name)

    monkeypatch.setattr(
        "deeptutor.knowledge.initializer.initialize_knowledge_base", fake_initialize
    )
    monkeypatch.setattr(
        build_kbs,
        "_index_stats",
        lambda _kb_dir: {
            "chunk_count": 1,
            "page_count": 1,
            "signatures": {},
            "page_counts": {"a.md": 4},
        },
    )

    entry = build_kbs._build_one(
        "kb_papers_a",
        kb,
        source_root=tmp_path / "src",
        kb_base=_kb_base(tmp_path),
        home=tmp_path / "home",
        existed=False,
        prune=[],
        engines={},
        warnings=build_kbs._WarningCapture(),
        started=time.monotonic(),
    )

    assert entry["status"] == "built"
    meta = json.loads((kb_dir / "doc_meta.json").read_text(encoding="utf-8"))
    # The previous content's facts, generated title and status are all gone.
    assert meta["a.md"]["bib"] == {"page_count": 4}
    assert meta["a.md"]["sha256"] == sha


def test_pdf_facts_are_measured_before_the_doc_meta_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager

    import deeptutor.services.rag.book_meta_publish as publish
    from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount

    from .conftest import pdf_bytes

    data = pdf_bytes("facts")
    sha = owui(tmp_path / "src", "fd", "d.pdf", data)
    plan = _plan(tmp_path, [_doc("d.pdf", sha, "owui_uploads/fd_d.pdf", "pdf")])
    kb = json.loads(plan.read_text(encoding="utf-8"))["kbs"]["kb_papers_a"]

    async def fake_initialize(*, kb_name, source_files, base_dir, rag_provider):
        raw = Path(base_dir) / kb_name / "raw"
        raw.mkdir(parents=True, exist_ok=True)
        for source in source_files:
            shutil.copy2(source, raw / Path(source).name)

    monkeypatch.setattr(
        "deeptutor.knowledge.initializer.initialize_knowledge_base", fake_initialize
    )
    monkeypatch.setattr(
        build_kbs,
        "_index_stats",
        lambda _kb_dir: {
            "chunk_count": 1,
            "page_count": 1,
            "signatures": {},
            "page_counts": {"d.pdf": 1},
        },
    )

    events: list[str] = []
    real_lock = publish.doc_meta_lock
    real_facts = DocMetaPageCount.pdf_facts.__func__

    @contextmanager
    def tracking_lock(root):
        events.append("lock:enter")
        try:
            with real_lock(root):
                yield
        finally:
            events.append("lock:exit")

    def tracking_facts(cls, path):
        events.append("facts")
        return real_facts(cls, path)

    monkeypatch.setattr(publish, "doc_meta_lock", tracking_lock)
    monkeypatch.setattr(DocMetaPageCount, "pdf_facts", classmethod(tracking_facts))

    entry = build_kbs._build_one(
        "kb_papers_a",
        kb,
        source_root=tmp_path / "src",
        kb_base=_kb_base(tmp_path),
        home=tmp_path / "home",
        existed=False,
        prune=[],
        engines={},
        warnings=build_kbs._WarningCapture(),
        started=time.monotonic(),
    )

    assert entry["status"] == "built"
    assert events == ["facts", "lock:enter", "lock:exit"]


def test_existing_kb_with_changed_plan_needs_rebuild_flag(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    changed = _plan(tmp_path, docs[:1])
    entry = _build(tmp_path, changed)["kbs"]["kb_papers_a"]
    assert entry["status"] == "refused" and "--rebuild" in entry["reason"]


def _state(tmp_path, kb="kb_papers_a"):
    return json.loads((_kb_base(tmp_path) / kb / "mig13c3_build.json").read_text(encoding="utf-8"))


def test_rebuild_refuses_unexpected_raw_files_and_keeps_them(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    raw = _kb_base(tmp_path) / "kb_papers_a" / "raw"
    write(raw / "user_added.md", "SYNTH my own notes\n")
    entry = _build(tmp_path, _plan(tmp_path, docs[:1]), rebuild=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "refused"
    assert entry["unexpected_raw"] == ["b.md", "user_added.md"]
    assert sorted(p.name for p in raw.iterdir()) == ["a.md", "b.md", "user_added.md"]
    assert _state(tmp_path)["status"] == "ready"


def test_rebuild_prune_quarantines_instead_of_deleting(tmp_path):
    docs = _two_md(tmp_path)
    cache = tmp_path / "cache"
    write(cache / "keep.txt", "cache stays")
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    kb_dir = _kb_base(tmp_path) / "kb_papers_a"
    write(kb_dir / "raw" / "user_added.md", "SYNTH my own notes\n")
    entry = _build(tmp_path, _plan(tmp_path, docs[:1]), rebuild=True, prune=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "rebuilt"
    assert sorted(p.name for p in (kb_dir / "raw").iterdir()) == ["a.md"]
    assert len(entry["quarantined"]) == 2
    for relative in entry["quarantined"]:
        assert relative.startswith(".mig13c3_quarantine/") and (kb_dir / relative).is_file()
    assert (kb_dir / entry["quarantined"][-1]).read_text(encoding="utf-8").startswith("SYNTH")
    report = json.loads(Path(entry["report_path"]).read_text(encoding="utf-8"))
    assert report["quarantined"] == entry["quarantined"]
    assert list(json.loads((kb_dir / "doc_meta.json").read_text(encoding="utf-8"))) == ["a.md"]
    assert (cache / "keep.txt").read_text() == "cache stays"
    assert _build(tmp_path, _plan(tmp_path, docs[:1]))["kbs"]["kb_papers_a"]["status"] == "unchanged"
    assert _state(tmp_path)["report_path"] == "mig13c3_build_report.json"  # relative to the KB dir


def test_rebuild_refuses_a_directory_without_state_file(tmp_path):
    write(_kb_base(tmp_path) / "kb_papers_a" / "raw" / "theirs.md", "SYNTH foreign\n")
    plan = _plan(tmp_path, _two_md(tmp_path))
    for kwargs in ({}, {"rebuild": True}, {"rebuild": True, "prune": True}):
        entry = _build(tmp_path, plan, **kwargs)["kbs"]["kb_papers_a"]
        assert entry["status"] == "refused" and "mig13c3_build.json" in entry["reason"]
    assert [p.name for p in (_kb_base(tmp_path) / "kb_papers_a" / "raw").iterdir()] == ["theirs.md"]


def test_rebuild_marks_kb_config_ready_with_reindex_action(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    assert _build(tmp_path, _plan(tmp_path, docs), rebuild=True)["kbs"]["kb_papers_a"]["status"] == "rebuilt"
    config = json.loads((_kb_base(tmp_path) / "kb_config.json").read_text(encoding="utf-8"))["knowledge_bases"]["kb_papers_a"]
    assert config["status"] == "ready"
    assert "progress" not in config
    assert config["last_indexed_action"] == "reindex"
    assert config["purpose"] == "literature" and config["parse_policy"] == "cache_only"
    metadata = json.loads((_kb_base(tmp_path) / "kb_papers_a" / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["last_indexed_action"] == "reindex"


def test_failed_rebuild_is_reported_and_state_is_not_ready(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    src = tmp_path / "src"
    empty = owui(src, "fe", "empty.md", "\n")
    bad = _plan(tmp_path, [_doc("empty.md", empty, "owui_uploads/fe_empty.md")])
    entry = _build(tmp_path, bad, rebuild=True, prune=True)["kbs"]["kb_papers_a"]
    assert entry["status"] == "failed"
    state = _state(tmp_path)
    assert state["status"] == "failed" and state["fingerprint"] is None and state["error"]
    report = json.loads(Path(entry["report_path"]).read_text(encoding="utf-8"))
    assert report["status"] == "failed" and report["error"]
    config = json.loads((_kb_base(tmp_path) / "kb_config.json").read_text(encoding="utf-8"))["knowledge_bases"]["kb_papers_a"]
    assert config["status"] == "error"
    again = _build(tmp_path, bad)["kbs"]["kb_papers_a"]
    assert again["status"] == "refused" and "did not finish" in again["reason"]


@pytest.mark.parametrize("existed", [False, True])
def test_one_planned_file_without_text_fails_the_build(tmp_path, existed):
    docs = _two_md(tmp_path)
    if existed:
        assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    empty = owui(tmp_path / "src", "fe", "empty.md", "\n")
    plan = _plan(tmp_path, [*docs, _doc("empty.md", empty, "owui_uploads/fe_empty.md")])
    entry = _build(tmp_path, plan, rebuild=existed)["kbs"]["kb_papers_a"]
    assert entry["status"] == "failed"
    assert "empty.md" in _state(tmp_path)["error"]
    config = json.loads((_kb_base(tmp_path) / "kb_config.json").read_text(encoding="utf-8"))
    assert config["knowledge_bases"]["kb_papers_a"]["status"] == "error"


def test_refusal_reasons_are_distinct_and_drift_is_reported(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    assert "plan differs" in _build(tmp_path, _plan(tmp_path, docs[:1]))["kbs"]["kb_papers_a"]["reason"]
    config_path = _kb_base(tmp_path) / "kb_config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["knowledge_bases"]["kb_papers_a"]["parse_policy"] = "live"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    entry = _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]
    assert entry["status"] == "drifted" and any("parse_policy" in line for line in entry["drift"])
    (_kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json").unlink()
    entry = _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]
    assert any("doc_meta.json" in line for line in entry["drift"])
    assert _build(tmp_path, _plan(tmp_path, docs), rebuild=True)["kbs"]["kb_papers_a"]["status"] == "rebuilt"
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "unchanged"


def test_md_source_sha_is_checked_in_preflight(tmp_path):
    docs = _two_md(tmp_path)
    docs[0]["sha256"] = "ab" * 32
    entry = _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]
    assert entry["status"] == "refused" and "sha256" in entry["missing"][0]["reason"]
    assert not _kb_base(tmp_path).exists()


def test_docx_is_refused_under_cache_only(tmp_path):
    src = tmp_path / "src"
    docx = owui(src, "fd", "lesson.docx", b"not a real docx")
    plan = _plan(tmp_path, [_doc("lesson.docx", docx, "owui_uploads/fd_lesson.docx", "txt")])
    entry = _build(tmp_path, plan)["kbs"]["kb_papers_a"]
    assert entry["status"] == "failed"
    assert "cache_only" in entry["reason"] and ".docx" in entry["reason"]


def test_unknown_only_kb_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        _build(tmp_path, _plan(tmp_path, _two_md(tmp_path)), only="tm_nowhere")
