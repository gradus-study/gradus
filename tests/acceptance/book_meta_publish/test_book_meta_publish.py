"""Bib record, match, publish, CLI, index, projection.

Offline only. An autouse guard fails any test that touches a real socket or constructs an httpx
client. Synthetic fixtures only (no book text, no real titles), no LLM, no network.
Imports of new names are lazy, so each test reports its own missing interface.

Required interface (fixed names):

1. deeptutor/services/rag/book_meta_publish.py
   build_bib(merged_doc) -> dict                       # compact record, None-valued keys omitted
   match_documents(book_meta_docs, plan_docs, doc_meta) -> (matches, unmatched)
       plan_docs: flat list of kb_plan document entries, each carrying "kb"
       doc_meta:  {kb: {document_key: entry}} (the parsed <kb>/doc_meta.json files)
       matches:   {(kb, document_key): merged_doc}
   publish(kb_root, matches, *, dry_run=False) -> report   # report["written"] (int)
   scripts/book_meta_publish.py --book-meta <json> --plan <json> --kb-root <dir> [--dry-run]
       prints matched / unmatched / written counts; exit 0; exit 2 on unreadable inputs.

2. deeptutor/services/rag/book_meta_index.py
   BookMetaIndex(kb_root): get(kb, document_key) -> dict | None; title(kb, document_key) -> str

3. deeptutor/adapters/tm_service/retrieval_service.py
   project_bib_fields(source_row, *, kb, document_key, index) -> dict
       keys ⊆ {"book_title", "bib"}; "bib" omitted when there is no record.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
import importlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys

import httpx
import pytest

from tests._support.network import offline_network_guard

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PUBLISH_SCRIPT = ROOT / "scripts" / "book_meta_publish.py"
BAK_NAME = "doc_meta.json.bak-book-meta"

# Synthetic identifiers. ISBN-13 check digits verified. No real books.
ISBN_A = "9787111000013"
DOI_1 = "10.1000/syn.2020.001"

BIB_ALLOWED_KEYS = {
    "display_label",
    "kind",
    "language",
    "discipline",
    "title",
    "subtitle",
    "authors",
    "authors_et_al",
    "translators",
    "edition",
    "edition_num",
    "publisher",
    "publish_place",
    "year",
    "isbn",
    "doi",
    "container_title",
    "container_short",
    "volume",
    "issue",
    "pages",
    "article_number",
    "type",
    "sources",
}


def _mod(name: str):
    return importlib.import_module(name)


def _cell(value=None, source=None, confidence=None):
    return {"value": value, "source": source, "confidence": confidence}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    with offline_network_guard(
        monkeypatch, message="network blocked by the BOOK-META-D gate"
    ) as attempts:
        yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


@pytest.fixture(autouse=True)
def _no_http_client(monkeypatch):
    built: list = []

    def _boom(*args, **kwargs):
        built.append((args, kwargs))
        raise AssertionError("BOOK-META-D gate: an httpx client was constructed")

    monkeypatch.setattr(httpx, "Client", _boom)
    monkeypatch.setattr(httpx, "AsyncClient", _boom)
    monkeypatch.setattr(httpx, "HTTPTransport", _boom)
    yield built
    assert built == [], f"httpx client constructed: {built!r}"


# ---------------------------------------------------------------- synthetic fixtures


def _book_doc(**overrides):
    """A merged book document in the stage C output shape (values synthetic)."""
    fields = {
        "title": _cell("Linear Algebra", "cip", "high"),
        "subtitle": _cell(None),
        "authors": _cell(["Alice Brown Smith"], "cip", "high"),
        "edition": _cell("第2版", "cip", "high"),
        "edition_num": _cell(2, "cip", "high"),
        "publisher": _cell("Pub Press", "openlibrary", "medium"),
        "publish_place": _cell("Boston", "openlibrary", "medium"),
        "year": _cell(2011, "cip", "high"),
        "isbn": _cell(ISBN_A, "cip", "high"),
        "doi": _cell(None),
        "container_title": _cell(None),
        "volume": _cell(None),
        "issue": _cell(None),
        "pages": _cell(None),
        "translators": _cell(["Ann Lee"], "cip", "high"),
        "authors_et_al": _cell(None),
        "article_number": _cell(None),
        "container_short": _cell(None),
        "type": _cell(None),
        "series_note": _cell("Syn Series", "filename", "low"),
        "preprint_server": _cell(None),
        "language": _cell("en", "cip", "high"),
    }
    doc = {
        "source_path": "syn/linear-algebra.pdf",
        "sha256": "a" * 64,
        "kind": "book",
        "kb": "kb_textbooks",
        "discipline": "math",
        "fields": fields,
        "match": None,
        "review": [],
        "display_label": "Linear Algebra（第2版）",
        "candidates": {},
        "lookup": {},
    }
    doc.update(overrides)
    return doc


def _paper_doc(**overrides):
    fields = {
        "title": _cell("Graph Methods", "crossref", "high"),
        "subtitle": _cell(None),
        "authors": _cell([{"family": "Smith", "given": "Alice"}], "crossref", "high"),
        "edition": _cell(None),
        "edition_num": _cell(None),
        "publisher": _cell(None),
        "publish_place": _cell(None),
        "year": _cell(2019, "crossref", "high"),
        "isbn": _cell(None),
        "doi": _cell(DOI_1, "crossref", "high"),
        "container_title": _cell("Journal of Examples", "crossref", "high"),
        "volume": _cell("12", "crossref", "high"),
        "issue": _cell("3", "crossref", "high"),
        "pages": _cell("45-67", "crossref", "high"),
        "translators": _cell(None),
        "authors_et_al": _cell(None),
        "article_number": _cell(None),
        "container_short": _cell("J Ex", "crossref", "high"),
        "type": _cell("journal-article", "crossref", "high"),
        "series_note": _cell(None),
        "preprint_server": _cell(None),
        "language": _cell("en", "crossref", "high"),
    }
    doc = {
        "source_path": "syn/graph-methods.pdf",
        "sha256": "b" * 64,
        "kind": "paper",
        "kb": "kb_papers_a",
        "discipline": "math",
        "fields": fields,
        "match": None,
        "review": [],
        "display_label": "Graph Methods",
        "candidates": {},
        "lookup": {},
    }
    doc.update(overrides)
    return doc


def _doc_meta_entry(file_id: str, filename: str, kb: str, **extra):
    entry = {
        "discipline": "math",
        "upload_refs": [{"file_id": file_id, "filename": filename, "kb": kb}],
        "source_kind": "book",
        "tags": [],
    }
    entry.update(extra)
    return entry


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- build_bib


def test_build_bib_compact_record_shape_and_sources():
    pub = _mod("deeptutor.services.rag.book_meta_publish")
    bib = pub.build_bib(_book_doc())
    assert set(bib) <= BIB_ALLOWED_KEYS, f"unexpected keys: {set(bib) - BIB_ALLOWED_KEYS}"
    assert bib["display_label"] == "Linear Algebra（第2版）"
    assert bib["kind"] == "book"
    assert bib["language"] == "en"
    assert bib["discipline"] == "math"
    assert bib["title"] == "Linear Algebra"
    assert bib["authors"] == [{"name": "Alice Brown Smith"}]  # book string authors
    assert bib["translators"] == ["Ann Lee"]
    assert bib["edition"] == "第2版"
    assert bib["edition_num"] == 2
    assert bib["publisher"] == "Pub Press"
    assert bib["publish_place"] == "Boston"
    assert bib["year"] == 2011
    assert bib["isbn"] == ISBN_A
    assert bib["sources"]["title"] == "cip"
    assert bib["sources"]["publisher"] == "openlibrary"
    assert bib["sources"]["year"] == "cip"
    json.dumps(bib)  # plain JSON values only


def test_build_bib_omits_none_and_non_spec_keys():
    pub = _mod("deeptutor.services.rag.book_meta_publish")
    bib = pub.build_bib(_book_doc())
    for absent in (
        "subtitle",
        "doi",
        "container_title",
        "volume",
        "issue",
        "pages",
        "article_number",
        "authors_et_al",
        "series_note",
        "preprint_server",
        "source_path",
        "sha256",
        "kb",
        "match",
        "review",
    ):
        assert absent not in bib, f"{absent} must not appear in the compact record"
    assert "subtitle" not in bib.get("sources", {})


def test_build_bib_paper_keeps_structured_authors_and_container_fields():
    pub = _mod("deeptutor.services.rag.book_meta_publish")
    bib = pub.build_bib(_paper_doc())
    assert bib["kind"] == "paper"
    assert bib["authors"] == [{"family": "Smith", "given": "Alice"}]
    assert bib["container_title"] == "Journal of Examples"
    assert bib["container_short"] == "J Ex"
    assert bib["volume"] == "12"
    assert bib["issue"] == "3"
    assert bib["pages"] == "45-67"
    assert bib["doi"] == DOI_1
    assert bib["type"] == "journal-article"
    assert bib["sources"]["doi"] == "crossref"


# ---------------------------------------------------------------- match_documents


def _plan_entry(kb, *, sha=None, source_path=None, file_ids=(), filename="x.pdf"):
    entry = {
        "kb": kb,
        "source_path": source_path or "syn/other.pdf",
        "raw_name": filename,
        "kind": "pdf",
        "upload_refs": [{"kb": kb, "file_id": fid, "filename": filename} for fid in file_ids],
        "tags": [],
        "discipline": "math",
        "source_kind": "book",
        "name_source": "filename",
    }
    if sha is not None:
        entry["sha256"] = sha
    return entry


def test_match_joins_by_sha256_then_upload_file_id():
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    doc = _book_doc()
    plan = [
        _plan_entry(
            "kb_textbooks",
            sha="a" * 64,
            source_path="syn/linear-algebra.pdf",
            file_ids=["f-1"],
            filename="linear-algebra.pdf",
        )
    ]
    doc_meta = {
        "kb_textbooks": {"dk-linear": _doc_meta_entry("f-1", "linear-algebra.pdf", "kb_textbooks")}
    }
    matches, unmatched = mod.match_documents([doc], plan, doc_meta)
    assert set(matches) == {("kb_textbooks", "dk-linear")}
    assert matches[("kb_textbooks", "dk-linear")]["sha256"] == "a" * 64
    assert unmatched == []


def test_match_joins_by_source_path_when_plan_has_no_sha():
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    doc = _book_doc()
    plan = [
        _plan_entry(
            "kb_textbooks",
            source_path="syn/linear-algebra.pdf",
            file_ids=["f-2"],
            filename="la.pdf",
        )
    ]
    doc_meta = {"kb_textbooks": {"dk-la": _doc_meta_entry("f-2", "la.pdf", "kb_textbooks")}}
    matches, unmatched = mod.match_documents([doc], plan, doc_meta)
    assert ("kb_textbooks", "dk-la") in matches
    assert unmatched == []


def test_match_reports_unmatched_when_plan_has_no_entry():
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    doc = _book_doc(source_path="syn/unknown.pdf", sha256="c" * 64)
    plan = [_plan_entry("kb_textbooks", sha="d" * 64, file_ids=["f-9"], filename="other.pdf")]
    doc_meta = {"kb_textbooks": {"dk-other": _doc_meta_entry("f-9", "other.pdf", "kb_textbooks")}}
    matches, unmatched = mod.match_documents([doc], plan, doc_meta)
    assert matches == {}
    assert len(unmatched) == 1
    item = unmatched[0]
    assert item == "syn/unknown.pdf" or (
        isinstance(item, dict) and item.get("source_path") == "syn/unknown.pdf"
    )


def test_match_fallback_exact_filename_when_join_fails():
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    doc = _book_doc(source_path="syn/exact-name.pdf", sha256="e" * 64)
    # No plan entry for this document; the doc_meta upload filename equals the basename exactly.
    doc_meta = {
        "kb_textbooks": {"dk-exact": _doc_meta_entry("f-77", "exact-name.pdf", "kb_textbooks")}
    }
    matches, unmatched = mod.match_documents([doc], [], doc_meta)
    assert ("kb_textbooks", "dk-exact") in matches
    assert unmatched == []


def test_match_fallback_filename_is_case_sensitive():
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    doc = _book_doc(source_path="syn/Case-Name.PDF", sha256="f" * 64)
    doc_meta = {
        "kb_textbooks": {"dk-case": _doc_meta_entry("f-78", "case-name.pdf", "kb_textbooks")}
    }
    matches, unmatched = mod.match_documents([doc], [], doc_meta)
    assert matches == {}
    assert len(unmatched) == 1


# ---------------------------------------------------------------- publish


def _kb_fixture(tmp_path: Path) -> Path:
    kb_root = tmp_path / "kbs"
    entries = {
        "dk1": _doc_meta_entry("f-1", "linear-algebra.pdf", "kb_textbooks", tags=["keep-me"]),
        "dk2": _doc_meta_entry("f-2", "other.pdf", "kb_textbooks", discipline="physics"),
    }
    _write_json(kb_root / "kb_textbooks" / "doc_meta.json", entries)
    return kb_root


def test_publish_writes_bib_and_leaves_other_keys_untouched(tmp_path):
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    kb_root = _kb_fixture(tmp_path)
    path = kb_root / "kb_textbooks" / "doc_meta.json"
    before = json.loads(path.read_text(encoding="utf-8"))
    doc = _book_doc()
    report = mod.publish(kb_root, {("kb_textbooks", "dk1"): doc}, dry_run=False)
    assert report["written"] == 1
    after = json.loads(path.read_text(encoding="utf-8"))
    assert set(after) == set(before)
    assert after["dk1"]["bib"] == mod.build_bib(doc)
    for key, value in before["dk1"].items():
        assert after["dk1"][key] == value, f"dk1.{key} changed"
    assert after["dk2"] == before["dk2"]


def test_publish_backs_up_once_and_never_overwrites_backup(tmp_path):
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    kb_root = _kb_fixture(tmp_path)
    path = kb_root / "kb_textbooks" / "doc_meta.json"
    bak = kb_root / "kb_textbooks" / BAK_NAME
    original = path.read_bytes()
    mod.publish(kb_root, {("kb_textbooks", "dk1"): _book_doc()}, dry_run=False)
    assert bak.exists()
    assert bak.read_bytes() == original
    newer = _book_doc(display_label="Second Pass（第3版）")
    newer["fields"]["title"]["value"] = "Second Pass"
    mod.publish(kb_root, {("kb_textbooks", "dk1"): newer}, dry_run=False)
    assert bak.read_bytes() == original, "an existing backup must not be overwritten"
    current = json.loads(path.read_text(encoding="utf-8"))
    assert current["dk1"]["bib"]["title"] == "Second Pass"


def test_publish_is_idempotent_on_repeat(tmp_path):
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    kb_root = _kb_fixture(tmp_path)
    path = kb_root / "kb_textbooks" / "doc_meta.json"
    matches = {("kb_textbooks", "dk1"): _book_doc()}
    mod.publish(kb_root, matches, dry_run=False)
    first = path.read_bytes()
    mod.publish(kb_root, matches, dry_run=False)
    assert path.read_bytes() == first


def test_publish_dry_run_writes_nothing(tmp_path):
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    kb_root = _kb_fixture(tmp_path)
    path = kb_root / "kb_textbooks" / "doc_meta.json"
    original = path.read_bytes()
    mod.publish(kb_root, {("kb_textbooks", "dk1"): _book_doc()}, dry_run=True)
    assert path.read_bytes() == original
    assert not (kb_root / "kb_textbooks" / BAK_NAME).exists()


def test_publish_is_atomic_and_never_creates_entries(tmp_path):
    mod = _mod("deeptutor.services.rag.book_meta_publish")
    kb_root = _kb_fixture(tmp_path)
    mod.publish(
        kb_root,
        {("kb_textbooks", "dk1"): _book_doc(), ("kb_textbooks", "dk-missing"): _book_doc()},
        dry_run=False,
    )
    names = sorted(p.name for p in (kb_root / "kb_textbooks").iterdir())
    assert names == sorted(["doc_meta.json", BAK_NAME]), f"temp residue or extra files: {names}"
    data = json.loads((kb_root / "kb_textbooks" / "doc_meta.json").read_text(encoding="utf-8"))
    assert "dk-missing" not in data, "publish must not create entries that doc_meta.json lacks"


# ---------------------------------------------------------------- CLI


def _cli_inputs(tmp_path: Path, *, with_unmatched: bool):
    book_meta = {
        "schema": "book_meta",
        "version": 1,
        "stage": "C",
        "generated_at": "2026-11-11T00:00:00",
        "documents": [_book_doc()],
    }
    if with_unmatched:
        extra = _book_doc(source_path="syn/lost.pdf", sha256="9" * 64)
        book_meta["documents"].append(extra)
    plan = {
        "schema": "kb_plan",
        "version": 1,
        "excluded": [],
        "unresolved": [],
        "merge_conflicts": [],
        "translations_without_original": [],
        "kbs": {
            "kb_textbooks": {
                "display_name": "syn",
                "purpose": "",
                "tag_weights": {},
                "documents": [
                    _plan_entry(
                        "kb_textbooks",
                        sha="a" * 64,
                        source_path="syn/linear-algebra.pdf",
                        file_ids=["f-1"],
                        filename="linear-algebra.pdf",
                    )
                ],
            }
        },
    }
    bm = tmp_path / "book_meta.json"
    pl = tmp_path / "kb_plan.json"
    _write_json(bm, book_meta)
    _write_json(pl, plan)
    kb_root = _kb_fixture(tmp_path)
    _write_json(
        kb_root / "kb_textbooks" / "metadata.json",
        {
            "library_search_documents": {
                "syn/linear-algebra.pdf": {"document_id": "dk1", "path": "syn/linear-algebra.pdf"}
            }
        },
    )
    return bm, pl, kb_root


def _run_cli(args):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, str(PUBLISH_SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def test_cli_exit_zero_prints_counts_and_writes(tmp_path):
    bm, pl, kb_root = _cli_inputs(tmp_path, with_unmatched=True)
    before = (kb_root / "kb_textbooks" / "doc_meta.json").read_bytes()
    proc = _run_cli(["--book-meta", str(bm), "--plan", str(pl), "--kb-root", str(kb_root)])
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    for label in ("matched", "unmatched", "written"):
        assert label in out, f"missing count label {label!r}: {out!r}"
    import re

    assert re.search(r"(?<!un)matched\D{0,4}1\b", out), out
    assert re.search(r"(?<!\w)unmatched\D{0,4}1\b", out), out
    assert re.search(r"written\D{0,4}1\b", out), out
    assert (kb_root / "kb_textbooks" / "doc_meta.json").read_bytes() != before


def test_cli_dry_run_writes_nothing(tmp_path):
    bm, pl, kb_root = _cli_inputs(tmp_path, with_unmatched=False)
    before = (kb_root / "kb_textbooks" / "doc_meta.json").read_bytes()
    proc = _run_cli(
        ["--book-meta", str(bm), "--plan", str(pl), "--kb-root", str(kb_root), "--dry-run"]
    )
    assert proc.returncode == 0, proc.stderr
    assert (kb_root / "kb_textbooks" / "doc_meta.json").read_bytes() == before
    assert not (kb_root / "kb_textbooks" / BAK_NAME).exists()


def test_cli_unreadable_inputs_exit_2(tmp_path):
    # Python also exits 2 when the script itself is missing; require the script so this cannot pass vacuously.
    assert PUBLISH_SCRIPT.is_file(), "scripts/book_meta_publish.py is missing"
    _, pl, kb_root = _cli_inputs(tmp_path, with_unmatched=False)
    missing = tmp_path / "no_such_book_meta.json"
    proc = _run_cli(["--book-meta", str(missing), "--plan", str(pl), "--kb-root", str(kb_root)])
    assert proc.returncode == 2
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    proc = _run_cli(["--book-meta", str(broken), "--plan", str(pl), "--kb-root", str(kb_root)])
    assert proc.returncode == 2


# ---------------------------------------------------------------- BookMetaIndex


def _index_fixture(tmp_path: Path):
    kb_root = tmp_path / "kbs"
    bib = {
        "display_label": "Linear Algebra（第2版）",
        "kind": "book",
        "title": "Linear Algebra",
        "sources": {"title": "cip"},
    }
    entries = {
        "dk1": _doc_meta_entry("f-1", "linear-algebra.pdf", "kb_textbooks", bib=bib),
        "dk2": _doc_meta_entry("f-2", "plain.pdf", "kb_textbooks"),
    }
    _write_json(kb_root / "kb_textbooks" / "doc_meta.json", entries)
    return kb_root


def test_index_get_and_title_lookups(tmp_path):
    idx_mod = _mod("deeptutor.services.rag.book_meta_index")
    kb_root = _index_fixture(tmp_path)
    index = idx_mod.BookMetaIndex(kb_root)
    rec = index.get("kb_textbooks", "dk1")
    assert rec is not None and rec["title"] == "Linear Algebra"
    assert index.title("kb_textbooks", "dk1") == "Linear Algebra（第2版）"


def test_index_missing_entries_return_none_or_empty(tmp_path):
    idx_mod = _mod("deeptutor.services.rag.book_meta_index")
    kb_root = _index_fixture(tmp_path)
    index = idx_mod.BookMetaIndex(kb_root)
    assert index.get("kb_textbooks", "dk2") is None  # entry without "bib"
    assert index.get("kb_textbooks", "absent") is None
    assert index.get("no_such_kb", "dk1") is None  # no doc_meta.json for this kb
    assert index.title("kb_textbooks", "dk2") == ""
    assert index.title("no_such_kb", "dk1") == ""


def test_index_cache_is_keyed_by_mtime_ns(tmp_path):
    idx_mod = _mod("deeptutor.services.rag.book_meta_index")
    kb_root = _index_fixture(tmp_path)
    path = kb_root / "kb_textbooks" / "doc_meta.json"
    index = idx_mod.BookMetaIndex(kb_root)
    assert index.title("kb_textbooks", "dk1") == "Linear Algebra（第2版）"
    stat = os.stat(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    data["dk1"]["bib"]["display_label"] = "Changed Label"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # same mtime_ns: cached value stays
    assert index.title("kb_textbooks", "dk1") == "Linear Algebra（第2版）"
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # new mtime_ns: reload
    assert index.title("kb_textbooks", "dk1") == "Changed Label"


# ---------------------------------------------------------------- retrieval projection


def _projection_index(tmp_path: Path):
    idx_mod = _mod("deeptutor.services.rag.book_meta_index")
    kb_root = _index_fixture(tmp_path)
    return idx_mod.BookMetaIndex(kb_root)


def test_projection_search_source_gets_display_label_and_record(tmp_path):
    rt = _mod("deeptutor.adapters.tm_service.retrieval_service")
    index = _projection_index(tmp_path)
    row = {
        "title": "linear-algebra.pdf",
        "document_key": "dk1",
        "text": "synthetic",
        "page": 3,
        "chunk_id": "c-1",
    }
    before = copy.deepcopy(row)
    out = rt.project_bib_fields(row, kb="kb_textbooks", document_key="dk1", index=index)
    assert set(out) <= {"book_title", "bib"}
    assert out["book_title"] == "Linear Algebra（第2版）"
    assert out["bib"]["title"] == "Linear Algebra"
    assert row == before, "the source row must not be mutated"


def test_projection_matches_the_document_key_exactly(tmp_path):
    rt = _mod("deeptutor.adapters.tm_service.retrieval_service")
    near = rt.project_bib_fields(
        {"document_key": "DK1"},
        kb="kb_textbooks",
        document_key="DK1",
        index=_projection_index(tmp_path),
    )
    assert near["book_title"] == ""  # no bib for "DK1": empty, never a filename


def test_projection_never_uses_filename_and_omits_absent_bib(tmp_path):
    rt = _mod("deeptutor.adapters.tm_service.retrieval_service")
    index = _projection_index(tmp_path)
    row = {
        "title": "plain.pdf",
        "document_key": "dk2",
        "text": "synthetic",
        "page": 1,
        "chunk_id": "c-2",
    }
    out = rt.project_bib_fields(row, kb="kb_textbooks", document_key="dk2", index=index)
    assert out.get("book_title", "") == ""
    assert "bib" not in out
    assert "plain.pdf" not in str(out)
    for key, value in out.items():
        if key == "book_title":
            assert not str(value).lower().endswith((".pdf", ".docx", ".md", ".txt"))
