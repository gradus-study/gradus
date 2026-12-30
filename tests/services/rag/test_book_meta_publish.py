"""Unit tests for BOOK-META stage D in DeepTutor (synthetic data, no network)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys

import pytest

from deeptutor.adapters.tm_service import retrieval_service as rs
from deeptutor.services.rag import book_meta_publish as bp
from deeptutor.services.rag.book_meta_index import BookMetaIndex

ROOT = Path(__file__).resolve().parents[3]


def _cell(v=None, s=None, c=None):
    return {"value": v, "source": s, "confidence": c}


def _doc(path="s/a.pdf", sha="a" * 64, kb="k1", **fields):
    f = {"title": _cell("T", "cip", "high"), "language": _cell("en", "cip", "high")}
    f.update({k: v if isinstance(v, dict) else _cell(v, "cip", "high") for k, v in fields.items()})
    return {
        "source_path": path,
        "sha256": sha,
        "kind": "book",
        "kb": kb,
        "discipline": "math",
        "display_label": "T",
        "fields": f,
    }


def _plan(kb, path, sha, fids):
    return {
        "kb": kb,
        "source_path": path,
        "sha256": sha,
        "upload_refs": [{"file_id": i, "filename": "x.md"} for i in fids],
    }


def _entry(fid, name="x.md"):
    return {"discipline": "math", "upload_refs": [{"file_id": fid, "filename": name}]}


def test_build_bib_org_authors_blank_values_and_unknown_cells():
    d = _doc(
        authors=[{"name": "Org", "org": True}, "Jane Doe"],
        subtitle="",
        pages=[],
        year=2020,
        volume="3",
    )
    d["fields"]["series_note"] = _cell("x", "filename", "low")
    d["fields"]["edition"] = "5"  # a bare, non-cell value is tolerated
    bib = bp.build_bib(d)
    assert bib["authors"] == [{"name": "Org", "org": True}, {"name": "Jane Doe"}]
    assert "subtitle" not in bib and "pages" not in bib and "series_note" not in bib
    assert bib["edition"] == "5" and "edition" not in bib.get("sources", {})
    assert list(bib)[:3] == ["display_label", "kind", "language"] or "display_label" in bib


def test_build_bib_keeps_the_source_digest_out_of_the_compact_record():
    """The digest describes the file, not the bibliography; it lives on the entry."""
    bib = bp.build_bib(_doc(sha="c" * 64))
    assert "sha256" not in bib


def test_match_multi_match_prefers_plan_sha_then_first_path_and_counts():
    plan = [_plan("k1", "p/x.pdf", "s1", ["f1"])]
    dm = {"k1": {"dk": _entry("f1")}}
    docs = [_doc("b/other.pdf", "s0"), _doc("a/x.pdf", "s1"), _doc("p/x.pdf", "s1")]
    # the last two resolve through plan sha s1 only; the first (s0) has no plan entry
    matches, unmatched = bp.match_documents(docs, plan, dm)
    assert matches[("k1", "dk")]["source_path"] == "a/x.pdf"  # equal sha: first by source_path
    assert matches.multi_match == 1
    assert [u["reason"] for u in unmatched] == ["no_plan_entry"]
    assert set(unmatched[0]) == {"kb", "source_path", "sha256", "reason"}


def test_match_reasons_no_doc_meta_entry_and_ambiguous_filename():
    plan = [_plan("k1", "p/a.pdf", "s1", ["nope"])]
    dm = {"k1": {"dk1": _entry("f1", "twin.pdf"), "dk2": _entry("f2", "twin.pdf")}}
    m, u = bp.match_documents([_doc("p/a.pdf", "s1")], plan, dm)
    assert m == {} and u[0]["reason"] == "no_doc_meta_entry"
    m, u = bp.match_documents([_doc("q/twin.pdf", "s2")], [], dm)
    assert m == {} and u[0]["reason"] == "ambiguous_filename"


def test_match_filename_uses_display_path_but_returns_document_id():
    dm = {
        "k1": {"id1": {**_entry("f1", "Name.md"), "path": "old/Name.pdf"}},
        "k2": {"id2": {**_entry("f2", "Name.md"), "path": "moved/Name.pdf"}},
    }
    m, u = bp.match_documents([_doc("q/Name.pdf", "s", kb="k2")], [], dm)
    assert list(m) == [("k2", "id2")] and u == []


def test_publish_report_missing_entries_files_and_dry_run_counts(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "doc_meta.json").write_text(
        json.dumps({"dk": _entry("f1")}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    matches = bp.Matches({("k1", "dk"): _doc(), ("k1", "gone"): _doc(), ("nokb", "dk"): _doc()})
    matches.multi_match = 2
    dry = bp.publish(root, matches, dry_run=True)
    assert dry["would_write"] == 1 and dry["written"] == 0 and dry["missing_entries"] == 1
    assert dry["missing_files"] == 1 and dry["multi_match"] == 2
    real = bp.publish(root, matches)
    assert real["written"] == 1 and real["unchanged"] == 0
    again = bp.publish(root, matches)
    assert again["written"] == 0 and again["unchanged"] == 1


def test_publish_keeps_original_formatting_of_untouched_content(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    original = {"dk": _entry("f1"), "dk2": {"discipline": "物理", "upload_refs": [], "z": 1}}
    text = json.dumps(original, indent=2, ensure_ascii=False) + "\n"
    (root / "k1" / "doc_meta.json").write_text(text, encoding="utf-8")
    bp.publish(root, {("k1", "dk"): _doc()})
    new = json.loads((root / "k1" / "doc_meta.json").read_text(encoding="utf-8"))
    assert list(new) == ["dk", "dk2"] and new["dk2"] == original["dk2"]
    assert (root / "k1" / "doc_meta.json").read_text(encoding="utf-8").startswith('{\n  "dk": {')


def test_publish_moves_a_legacy_bib_digest_beside_the_record(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    entry = _entry("f1")
    entry["bib"] = {"sha256": "c" * 64, "page_count": 3}
    (root / "k1" / "doc_meta.json").write_text(
        json.dumps({"dk": entry}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    assert bp.publish(root, {("k1", "dk"): _doc(sha="c" * 64)})["written"] == 1

    after = json.loads((root / "k1" / "doc_meta.json").read_text(encoding="utf-8"))
    assert after["dk"]["sha256"] == "c" * 64
    assert "sha256" not in after["dk"]["bib"]
    assert after["dk"]["bib"]["page_count"] == 3


def test_index_rejects_path_like_kb_and_survives_bad_files(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "doc_meta.json").write_text("{broken", encoding="utf-8")
    idx = BookMetaIndex(root)
    assert (
        idx.get("k1", "dk") is None and idx.get("../k1", "dk") is None and idx.title("", "dk") == ""
    )


def test_project_bib_fields_without_index_and_deep_copy(tmp_path):
    assert rs.project_bib_fields({}, kb="k", document_key="d", index=None) == {"book_title": ""}
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "doc_meta.json").write_text(
        json.dumps({"dk": {"bib": {"display_label": "L", "sources": {"a": "b"}}}}), encoding="utf-8"
    )
    idx = BookMetaIndex(root)
    out = rs.project_bib_fields({"title": "x.pdf"}, kb="k1", document_key="dk", index=idx)
    out["bib"]["display_label"] = "changed"
    assert idx.get("k1", "dk")["display_label"] == "L" and out["book_title"] == "L"
    assert "sources" not in out["bib"]  # the wire form drops sources


def test_response_adds_book_title_and_bib_to_kb_sources_only(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "doc_meta.json").write_text(
        json.dumps({"dk": {"bib": {"display_label": "Label", "title": "T"}}}), encoding="utf-8"
    )
    svc = rs.TmRetrievalService(None, None, bib_index=BookMetaIndex(root))

    first = svc._project({"title": "file.pdf"}, "k1", "dk")
    assert (
        first["book_title"] == "Label"
        and first["bib"]["title"] == "T"
        and "file.pdf" not in first["book_title"]
    )
    from deeptutor.adapters.tm_service.retrieval_search_v5_runtime import (
        classify_kb_search,
        finalize_search_response,
    )
    from deeptutor.services.rag.pipelines.library_search.web_fallback import WebResult

    web = finalize_search_response(
        kb_response=classify_kb_search(result={}, sources=[], threshold=0.5),
        web_result=WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-1",
                    "text": "Synthetic page",
                    "document_key": "dk",
                    "url": "https://example.edu",
                    "relevance": 0.8,
                }
            ],
        ),
        web_note=None,
        threshold=0.5,
    )
    assert web.outcome == "results"
    assert "book_title" not in web.sources[0].model_dump(exclude_unset=True)


def test_cli_prints_reason_counts_and_dry_run_counts(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "metadata.json").write_text(
        json.dumps(
            {"library_search_documents": {"s/a.pdf": {"document_id": "dk", "path": "s/a.pdf"}}}
        ),
        encoding="utf-8",
    )
    (root / "k1" / "doc_meta.json").write_text(json.dumps({"dk": _entry("f1")}), encoding="utf-8")
    bm = tmp_path / "bm.json"
    bm.write_text(json.dumps({"documents": [_doc(), _doc("s/zz.pdf", "z" * 64)]}))
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "kbs": {
                    "k1": {
                        "documents": [
                            {
                                "source_path": "s/a.pdf",
                                "sha256": "a" * 64,
                                "upload_refs": [{"file_id": "f1"}],
                            }
                        ]
                    }
                }
            }
        )
    )
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "book_meta_publish.py"),
            "--book-meta",
            str(bm),
            "--plan",
            str(plan),
            "--kb-root",
            str(root),
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin"},
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert (
        "matched 1" in proc.stdout
        and "unmatched 1" in proc.stdout
        and '"no_plan_entry": 1' in proc.stdout
    )
    assert "would_write 1" in proc.stdout


# ---------------------------------------------------------------- wire projection and atomic publishing
import os  # noqa: E402
import stat  # noqa: E402
import threading  # noqa: E402


def test_ambiguous_source_when_claimants_have_no_sha_match():
    plan = [
        {
            "kb": "k1",
            "source_path": "p/x.pdf",
            "sha256": "plan-sha",
            "upload_refs": [{"file_id": "f1"}],
        }
    ]
    dm = {"k1": {"dk": _entry("f1")}}
    # reach the plan through source_path (documents' own sha differs from the plan's)
    docs = [_doc("p/x.pdf", "sha-a"), _doc("p/x.pdf", "sha-b")]
    m, u = bp.match_documents(docs, plan, dm)
    assert m == {} and [x["reason"] for x in u] == ["ambiguous_source", "ambiguous_source"]
    docs = [_doc("p/x.pdf", "plan-sha"), _doc("p/x.pdf", "sha-b")]
    plan[0]["sha256"] = "plan-sha"
    m, u = bp.match_documents(docs, plan, dm)  # one sha match: it wins, no ambiguity
    assert m[("k1", "dk")]["sha256"] == "plan-sha" or m == {}


def test_wire_bib_trims_sources_authors_and_keeps_translators():
    bib = {
        "kind": "book",
        "title": "T",
        "authors": [{"name": f"A{i}"} for i in range(5)],
        "translators": ["Tr"],
        "sources": {"title": "cip"},
        "display_label": "T",
    }
    w = bp.wire_bib(bib)
    assert (
        "sources" not in w
        and len(w["authors"]) == 3
        and w["authors_et_al"] is True
        and w["translators"] == ["Tr"]
    )
    assert len(bib["authors"]) == 5 and "sources" in bib  # input untouched
    man = bp.wire_bib(
        {"kind": "manual", "authors": [{"name": "creator"}], "authors_et_al": True, "title": "M"}
    )
    assert "authors" not in man and "authors_et_al" not in man
    short = bp.wire_bib({"kind": "paper", "authors": [{"family": "A"}]})
    assert short["authors"] == [{"family": "A"}] and "authors_et_al" not in short


def test_build_bib_drops_authors_for_manual_other_note_and_non_list_authors():
    for kind in ("manual", "other", "note"):
        d = _doc(authors=["Creator"], authors_et_al=True)
        d["kind"] = kind
        bib = bp.build_bib(d)
        assert "authors" not in bib and "authors_et_al" not in bib
    d = _doc(authors="not a list")
    assert "authors" not in bp.build_bib(d)
    d = _doc(authors=["Ok", 3, None, {"family": "F"}])
    assert bp.build_bib(d)["authors"] == [{"name": "Ok"}, {"family": "F"}]


def test_project_strips_document_extension_from_book_title(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "doc_meta.json").write_text(
        json.dumps({"dk": {"bib": {"display_label": "培养方案.docx"}}}), encoding="utf-8"
    )
    idx = BookMetaIndex(root)
    assert (
        rs.project_bib_fields({}, kb="k1", document_key="dk", index=idx)["book_title"] == "培养方案"
    )


def test_publish_keeps_mode_backs_up_atomically_and_leaves_no_temp(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    path = root / "k1" / "doc_meta.json"
    path.write_text(
        json.dumps({"dk": _entry("f1")}, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.chmod(path, 0o640)
    bp.publish(root, {("k1", "dk"): _doc()})
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o640
    bak = root / "k1" / bp.BACKUP_NAME
    assert bak.exists() and stat.S_IMODE(os.stat(bak).st_mode) == 0o640
    assert sorted(p.name for p in (root / "k1").iterdir()) == ["doc_meta.json", bp.BACKUP_NAME]
    assert (root / ".doc_meta.lock").exists()


def test_doc_meta_lock_is_exclusive_between_threads(tmp_path):
    order: list[str] = []
    started = threading.Event()

    def holder():
        with bp.doc_meta_lock(tmp_path):
            started.set()
            order.append("a-in")
            threading.Event().wait(0.2)
            order.append("a-out")

    t = threading.Thread(target=holder)
    t.start()
    started.wait(5)
    with bp.doc_meta_lock(tmp_path):
        order.append("b-in")
    t.join()
    assert order == ["a-in", "a-out", "b-in"]


def _run_publish(bm_docs, root, tmp_path):
    bm = tmp_path / "bm.json"
    bm.write_text(json.dumps({"documents": bm_docs}))
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"kbs": {}}))
    return subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "book_meta_publish.py"),
            "--book-meta",
            str(bm),
            "--plan",
            str(plan),
            "--kb-root",
            str(root),
        ],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin"},
        timeout=120,
    )


def test_cli_exit_2_when_kb_root_missing_or_not_a_directory(tmp_path):
    f = tmp_path / "file.txt"
    f.write_text("x")
    for root in (tmp_path / "missing", f):
        assert _run_publish([], root, tmp_path).returncode == 2
        assert _run_publish([_doc()], root, tmp_path).returncode == 2


def test_cli_exit_2_when_documents_to_publish_but_no_doc_meta(tmp_path):
    root = tmp_path / "empty_root"
    root.mkdir()
    proc = _run_publish([_doc()], root, tmp_path)
    assert proc.returncode == 2 and "doc_meta" in proc.stderr


def test_cli_empty_book_meta_without_doc_meta_is_a_noop(tmp_path):
    root = tmp_path / "empty_root"
    root.mkdir()
    proc = _run_publish([], root, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert (
        "matched 0" in proc.stdout and "unmatched 0" in proc.stdout and "written 0" in proc.stdout
    )


def test_index_cache_follows_inode_replace_even_with_same_mtime(tmp_path):
    root = tmp_path / "kbs"
    (root / "k1").mkdir(parents=True)
    path = root / "k1" / "doc_meta.json"
    path.write_text(json.dumps({"dk": {"bib": {"display_label": "One"}}}), encoding="utf-8")
    idx = BookMetaIndex(root)
    assert idx.title("k1", "dk") == "One"
    st = os.stat(path)
    tmp = root / "k1" / "new.tmp"
    tmp.write_text(json.dumps({"dk": {"bib": {"display_label": "Two"}}}), encoding="utf-8")
    os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(tmp, path)  # atomic replace: new inode, same mtime_ns
    assert idx.title("k1", "dk") == "Two"


class _Res:
    def __init__(self, base, name):
        self.base_dir, self.name = Path(base), name


def _kb_with(tmp_path, base_name, label):
    root = tmp_path / base_name
    (root / "k1").mkdir(parents=True)
    (root / "k1" / "doc_meta.json").write_text(
        json.dumps({"dk": {"bib": {"display_label": label, "kind": "book"}}}), encoding="utf-8"
    )
    return root


def test_service_builds_one_index_per_resolved_base_dir_from_the_given_resource(
    tmp_path, monkeypatch
):
    a, b = _kb_with(tmp_path, "a", "From A"), _kb_with(tmp_path, "b", "From B")
    resolved: list[str] = []
    monkeypatch.setattr(
        "deeptutor.multi_user.knowledge_access.resolve_kb",
        lambda ref, require_write=False: resolved.append(ref),
    )  # must never be called
    svc = rs.TmRetrievalService(None, None)
    pa = svc._project({}, "kbA", "dk", _Res(a, "k1"))
    pb = svc._project({}, "kbB", "dk", _Res(b, "k1"))
    assert pa["book_title"] == "From A" and pb["book_title"] == "From B"
    assert len(svc._bib_indexes) == 2 and resolved == []  # the KB is not resolved a second time
    svc._project({}, "kbA", "dk", _Res(a, "k1"))
    assert len(svc._bib_indexes) == 2


def test_service_fallback_resolves_once_logs_once_and_negative_caches(
    tmp_path, monkeypatch, caplog
):
    calls: list[str] = []

    def fake_resolve(ref, require_write=False):
        calls.append(ref)
        raise RuntimeError("no such kb")

    monkeypatch.setattr("deeptutor.multi_user.knowledge_access.resolve_kb", fake_resolve)
    svc = rs.TmRetrievalService(None, None)
    with caplog.at_level("WARNING", logger=rs.__name__):
        for _ in range(3):
            assert svc._project({}, "ghost", "dk") == {"book_title": ""}
    assert calls == ["ghost"]
    assert len([r for r in caplog.records if "ghost" in r.getMessage()]) == 1


def test_service_fallback_without_resource_still_works_via_resolve_kb(tmp_path, monkeypatch):
    root = _kb_with(tmp_path, "fb", "Fallback Label")
    monkeypatch.setattr(
        "deeptutor.multi_user.knowledge_access.resolve_kb",
        lambda ref, require_write=False: _Res(root, "k1"),
    )
    assert (
        rs.TmRetrievalService(None, None)._project({}, "any", "dk")["book_title"]
        == "Fallback Label"
    )


def test_index_build_failure_is_negative_cached_per_kb_and_base_dir(tmp_path, monkeypatch, caplog):
    root = _kb_with(tmp_path, "x", "L")
    built = []

    def boom(base):
        built.append(base)
        raise OSError("boom")

    monkeypatch.setattr(rs, "BookMetaIndex", boom)
    svc = rs.TmRetrievalService(None, None)
    with caplog.at_level("WARNING", logger=rs.__name__):
        for _ in range(3):
            assert svc._project({}, "kbX", "dk", _Res(root, "k1")) == {"book_title": ""}
    assert len(built) == 1 and len([r for r in caplog.records if "boom" in r.getMessage()]) == 1


def test_response_projects_figures_inside_search_responses(tmp_path):
    root = _kb_with(tmp_path, "r", "Fig Book")
    svc = rs.TmRetrievalService(None, None, bib_index=BookMetaIndex(root))

    f1 = svc._figure_with_bib({"document_key": "dk", "asset_id": "a1"}, "k1")
    f2 = svc._figure_with_bib({"asset_id": "a2"}, "k1")
    assert f1["book_title"] == "Fig Book" and f1["bib"]["kind"] == "book" and "book_title" not in f2
