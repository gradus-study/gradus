"""Offline book metadata candidates.

Synthetic strings and generated PDFs only:
no network, no LLM, no book text.
Imports of new names are lazy, so each test reports its own missing interface.

Required interface (fixed names):

1. deeptutor/services/rag/book_meta.py
   normalize_isbn(s) -> str | None
       strips spaces and hyphens; validates ISBN-10 or ISBN-13 check digit; returns ISBN-13 form;
       ISBN-10 is converted to a 978-prefixed ISBN-13 with a recomputed check digit.
   find_isbns(text, *, require_keyword=False) -> list[str]
       unique, in order of first appearance, normalized to ISBN-13. With require_keyword only
       numbers starting within 25 characters after "ISBN" or "书号". Handles "ISBN-13: 978-...",
       "ISBN 7-...", and fullwidth colons.
   parse_cip(text) -> dict | None
       keys: title, authors (list), publisher, edition, year, isbn. None when there is no CIP block.
   clean_filename(name) -> dict
       keys: title, author, edition, ordinal.
   usable_pdf_title(t) -> str | None
   classify_document(doc) -> str
       doc: kb_plan document dict (source_kind, discipline, tags, kb). Returns
       "note" | "book" | "paper" | "manual" | "other". Notes: source_kind "note" or tag "笔记".
       Notes are not books: they get no ISBN, CIP or Open Library lookup; citation label is the
       cleaned filename plus "笔记".

2. scripts/book_meta_extract.py  (CLI: --plan <kb_plan.json> --out <dir>
   --source-root <dir> --ocr-cache <dir> [--kb NAME])
   No network. Writes <out>/book_meta_candidates.json (top-level key "documents"; each item has
   "source_path" and "kind"; a note has kind "note" and no ISBN) and <out>/coverage.md.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import runpy
import socket
import sys
import threading
from typing import Iterator

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "book_meta_extract.py"

# Synthetic ISBNs. Check digits verified. No real titles or books.
V13_A = "9787111000013"  # 978-7-111-00001-3
V13_B = "9787111000020"  # 978-7-111-00002-0
V13_C = "9787543000179"  # 978-7-543-00017-9
V13_979 = "9791002000303"  # 979-10-02-00030-3
V13_BAD = "9787111000014"  # 978-7-111-00001-4 (bad check digit)
V10_A_AS13 = "9787111000051"  # ISBN-10 7-111-00005-6
V10_X_AS13 = "9783001002006"  # ISBN-10 3-00100-200-X


def _bm():
    return importlib.import_module("deeptutor.services.rag.book_meta")


# ---------------------------------------------------------------- normalize_isbn


def test_normalize_isbn13_hyphenated():
    assert _bm().normalize_isbn("978-7-111-00001-3") == V13_A


def test_normalize_isbn13_with_spaces():
    assert _bm().normalize_isbn("978 7 111 00001 3") == V13_A


def test_normalize_isbn10_converts_to_isbn13():
    assert _bm().normalize_isbn("7-111-00005-6") == V10_A_AS13


def test_normalize_isbn10_x_check_digit_and_lowercase():
    bm = _bm()
    assert bm.normalize_isbn("3-00100-200-X") == V10_X_AS13
    assert bm.normalize_isbn("300100200x") == V10_X_AS13


def test_normalize_bad_checksum_rejected():
    bm = _bm()
    assert bm.normalize_isbn("978-7-111-00001-4") is None
    assert bm.normalize_isbn("7-111-00005-0") is None


def test_normalize_wrong_length_or_garbage_rejected():
    bm = _bm()
    for s in ["978711100001", "97871110000131", "abc", "", "978-7-111-0000X-3"]:
        assert bm.normalize_isbn(s) is None, s


def test_normalize_979_prefix_accepted():
    assert _bm().normalize_isbn("979-10-02-00030-3") == V13_979


# ---------------------------------------------------------------- find_isbns


def test_find_isbns_unique_in_order_of_appearance():
    text = (
        "前言 ISBN 978-7-111-00001-3。附录 ISBN 978-7-111-00002-0 "
        "重印 ISBN 9787111000013"
    )
    assert _bm().find_isbns(text) == [V13_A, V13_B]


def test_find_isbns_keyword_isbn13_colon_form():
    assert _bm().find_isbns("ISBN-13: 978-7-111-00002-0", require_keyword=True) == [V13_B]


def test_find_isbns_keyword_isbn10_converted():
    assert _bm().find_isbns("ISBN 7-111-00005-6", require_keyword=True) == [V10_A_AS13]


def test_find_isbns_fullwidth_colon_and_shuhao_keyword():
    text = "ISBN：978-7-111-00001-3；书号：978-7-543-00017-9"
    assert _bm().find_isbns(text, require_keyword=True) == [V13_A, V13_C]


def test_find_isbns_keyword_distance_limit_25_chars():
    # 30 filler characters after "ISBN": outside the 25-character window. "书号 " is inside it.
    text = "ISBN " + "。" * 30 + "978-7-111-00001-3 书号 978-7-543-00017-9"
    assert _bm().find_isbns(text, require_keyword=True) == [V13_C]


def test_find_isbns_bare_number_needs_no_keyword():
    bm = _bm()
    text = "参考文献 9787543000179"
    assert bm.find_isbns(text) == [V13_C]
    assert bm.find_isbns(text, require_keyword=True) == []


def test_find_isbns_bad_checksum_and_empty_text_ignored():
    bm = _bm()
    assert bm.find_isbns("ISBN 978-7-111-00001-4") == []
    assert bm.find_isbns("") == []


# ---------------------------------------------------------------- parse_cip

CIP_BLOCK = (
    "图书在版编目（CIP）数据\n"
    "虚构电路理论/张三、李四主编. —2 版. —北京: 测试出版社, 2019.5\n"
    "ISBN 978-7-111-00001-3\n"
)


def test_parse_cip_full_block():
    d = _bm().parse_cip(CIP_BLOCK)
    assert d is not None
    assert d["title"] == "虚构电路理论"
    assert {"张三", "李四"} <= set(d["authors"])
    assert d["publisher"] == "测试出版社"
    assert "2" in str(d["edition"])
    assert str(d["year"])[:4] == "2019"
    assert d["isbn"] == V13_A


def test_parse_cip_isbn10_normalized():
    text = CIP_BLOCK.replace("ISBN 978-7-111-00001-3", "ISBN 7-111-00005-6")
    assert _bm().parse_cip(text)["isbn"] == V10_A_AS13


def test_parse_cip_none_without_cip_block():
    assert _bm().parse_cip("版权所有。ISBN 978-7-111-00001-3") is None


# ---------------------------------------------------------------- clean_filename


def test_clean_download_source_removed():
    d = _bm().clean_filename("Synthetic Circuit Notes (example-library.test, books.example.test).pdf")
    assert d["title"] == "Synthetic Circuit Notes"
    assert not d["author"]


def test_clean_author_in_parentheses_before_download_source():
    d = _bm().clean_filename(
        "Fake Signals Handbook (Jane Q. Doe) (example-library.test, books.example.test).pdf"
    )
    assert d["title"] == "Fake Signals Handbook"
    assert d["author"] == "Jane Q. Doe"


def test_clean_origin_and_timestamp_suffixes():
    bm = _bm()
    assert bm.clean_filename("Synthetic Guide_origin.pdf")["title"] == "Synthetic Guide"
    assert bm.clean_filename("Synthetic Guide_251201_142436.pdf")["title"] == "Synthetic Guide"


def test_clean_chinese_ordinal_and_edition():
    d = _bm().clean_filename("06. 虚构书名（第10版）.pdf")
    assert d["title"] == "虚构书名"
    assert str(d["ordinal"]) == "6"
    assert "10" in str(d["edition"])


def test_clean_double_dash_author_separator():
    d = _bm().clean_filename("Fake Title -- Author Name.pdf")
    assert d["title"] == "Fake Title"
    assert d["author"] == "Author Name"


def test_clean_ordinal_without_edition():
    d = _bm().clean_filename("01. 虚构讲义.pdf")
    assert d["title"] == "虚构讲义"
    assert str(d["ordinal"]) == "1"
    assert not d["edition"]


def test_clean_result_keys_fixed():
    assert set(_bm().clean_filename("x.pdf").keys()) == {"title", "author", "edition", "ordinal"}


# ---------------------------------------------------------------- usable_pdf_title


def test_usable_rejects_empty_and_untitled():
    bm = _bm()
    for s in ["", "   ", "Untitled", "untitled"]:
        assert bm.usable_pdf_title(s) is None, repr(s)


def test_usable_rejects_office_export_title():
    assert _bm().usable_pdf_title("Microsoft Word - Synthetic Draft") is None


def test_usable_rejects_file_names_with_extension():
    bm = _bm()
    assert bm.usable_pdf_title("fake_notes.pdf") is None
    assert bm.usable_pdf_title("Synthetic Draft.docx") is None


def test_usable_rejects_digits_punct_short_and_internal_ids():
    bm = _bm()
    for s in ["12345", "...", "ab", "barabasi14chapter1"]:
        assert bm.usable_pdf_title(s) is None, s


def test_usable_accepts_real_looking_titles():
    bm = _bm()
    assert bm.usable_pdf_title("Synthetic Circuit Theory") == "Synthetic Circuit Theory"
    assert bm.usable_pdf_title("  虚构电路理论  ") == "虚构电路理论"
    assert bm.usable_pdf_title("Synthetic 3rd Edition Notes") == "Synthetic 3rd Edition Notes"


# ---------------------------------------------------------------- classify_document


def _classify(doc: dict) -> str:
    return _bm().classify_document(doc)


def test_classify_note_by_source_kind_or_tag():
    assert _classify({"source_kind": "note", "tags": [], "discipline": "medicine", "kb": "tm_test"}) == "note"
    assert _classify({"source_kind": "textbook", "tags": ["笔记"], "discipline": "medicine", "kb": "tm_test"}) == "note"


def test_classify_book_paper_manual_other():
    bm = _bm()
    assert bm.classify_document({"source_kind": "textbook", "tags": [], "discipline": "engineering", "kb": "tm_test"}) == "book"
    assert bm.classify_document({"source_kind": "paper", "tags": [], "discipline": "medicine", "kb": "tm_test"}) == "paper"
    assert bm.classify_document({"source_kind": "manual", "tags": [], "discipline": "engineering", "kb": "tm_test"}) == "manual"
    assert bm.classify_document({}) == "other"
    assert bm.classify_document({"source_kind": "contest", "tags": [], "discipline": "contest", "kb": "tm_test"}) == "other"


# ---------------------------------------------------------------- scripts/book_meta_extract.py


def _make_pdf(path: Path, lines: list[str]) -> str:
    from tests._support.pdf_fixtures import PDFBuilder

    doc = PDFBuilder()
    page = doc.add_page()
    for index, line in enumerate(lines):
        page.text((72, 770 - 18 * index), line, fontsize=11)
    doc.write(path)
    return str(path)


def _doc_entry(source_path: str, raw_name: str) -> dict:
    return {
        "source_path": source_path,
        "raw_name": raw_name,
        "sha256": "0" * 64,
        "kind": "pdf",
        "upload_refs": [],
        "tags": [],
        "discipline": "engineering",
        "source_kind": "textbook",
        "name_source": "filename",
    }


def _plan(kbs: dict[str, list[dict]]) -> dict:
    return {
        "schema": "kb_plan",
        "version": 1,
        "kbs": {
            name: {
                "display_name": name,
                "purpose": "textbook",
                "tag_weights": {},
                "documents": docs,
            }
            for name, docs in kbs.items()
        },
        "excluded": [],
        "unresolved": [],
        "merge_conflicts": [],
        "translations_without_original": [],
    }


@contextmanager
def _offline_network_guard(monkeypatch) -> Iterator[list[str]]:
    attempts: list[str] = []
    owner = threading.current_thread()
    threads_at_start = set(threading.enumerate())

    def _refuse(*args, **kwargs):
        current = threading.current_thread()
        if current is owner or current not in threads_at_start:
            attempts.append(repr(args[:1]))
        raise OSError("network access attempted in offline stage A")

    class _NoSocket:
        def __init__(self, *args, **kwargs):
            _refuse(*args)

    monkeypatch.setattr(socket, "socket", _NoSocket)
    monkeypatch.setattr(socket, "create_connection", _refuse)
    monkeypatch.setattr(socket, "getaddrinfo", _refuse)
    yield attempts


def _run_cli_offline(monkeypatch, argv: list[str]) -> int:
    # The plans here use absolute paths and no OCR, so neither directory has to exist.
    paths = ["--source-root", "no-source-root", "--ocr-cache", "no-ocr-cache"]
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *argv, *paths])
    code: int = 0
    with _offline_network_guard(monkeypatch) as attempts:
        try:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        except SystemExit as exc:
            code = 0 if exc.code is None else exc.code if isinstance(exc.code, int) else 1
        assert attempts == [], f"network attempted: {attempts}"
    return code


def test_offline_network_guard_records_owner_and_new_thread_calls(monkeypatch):
    old_thread_ready = threading.Event()
    release_old_thread = threading.Event()

    def old_thread_call() -> None:
        old_thread_ready.set()
        release_old_thread.wait()
        with pytest.raises(OSError, match="network access attempted"):
            socket.getaddrinfo("stray.example", 443)

    old_thread = threading.Thread(target=old_thread_call)
    old_thread.start()
    assert old_thread_ready.wait(1)

    with _offline_network_guard(monkeypatch) as attempts:
        release_old_thread.set()
        with pytest.raises(OSError, match="network access attempted"):
            socket.getaddrinfo("synthetic.example", 443)

        def child_call() -> None:
            with pytest.raises(OSError, match="network access attempted"):
                socket.getaddrinfo("synthetic-child.example", 443)

        child = threading.Thread(target=child_call)
        child.start()
        child.join(1)
        assert not child.is_alive()

    old_thread.join(1)
    assert not old_thread.is_alive()
    assert attempts == ["('synthetic.example',)", "('synthetic-child.example',)"]


def test_cli_offline_writes_candidates_and_coverage(monkeypatch, tmp_path):
    p1 = _make_pdf(
        tmp_path / "synthetic_one.pdf",
        ["Synthetic Circuit Theory", "ISBN 978-7-111-00001-3", "Synthetic body text."],
    )
    p2 = _make_pdf(
        tmp_path / "synthetic_two.pdf", ["Fake Physiology Primer", "Synthetic body text."]
    )
    plan_path = tmp_path / "kb_plan.json"
    plan_path.write_text(
        json.dumps(
            _plan(
                {
                    "tm_test": [
                        _doc_entry(p1, "Synthetic Circuit Theory (Fake Author).pdf"),
                        _doc_entry(p2, "Fake Physiology Primer.pdf"),
                    ]
                }
            ),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    assert _run_cli_offline(monkeypatch, ["--plan", str(plan_path), "--out", str(out)]) == 0
    cand = out / "book_meta_candidates.json"
    cov = out / "coverage.md"
    assert cand.is_file() and cov.is_file()
    text = cand.read_text(encoding="utf-8")
    data = json.loads(text)
    assert "documents" in data
    assert {d["source_path"] for d in data["documents"]} == {p1, p2}
    assert V13_A in text
    assert "覆盖" in cov.read_text(encoding="utf-8")


def test_cli_kb_filter_limits_documents(monkeypatch, tmp_path):
    p1 = _make_pdf(tmp_path / "synthetic_one.pdf", ["Synthetic Circuit Theory"])
    p2 = _make_pdf(tmp_path / "synthetic_two.pdf", ["Fake Physiology Primer"])
    plan_path = tmp_path / "kb_plan.json"
    plan_path.write_text(
        json.dumps(
            _plan(
                {
                    "tm_test": [_doc_entry(p1, "Synthetic Circuit Theory.pdf")],
                    "tm_other": [_doc_entry(p2, "Fake Physiology Primer.pdf")],
                }
            ),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    code = _run_cli_offline(
        monkeypatch, ["--plan", str(plan_path), "--out", str(out), "--kb", "tm_test"]
    )
    assert code == 0
    data = json.loads((out / "book_meta_candidates.json").read_text(encoding="utf-8"))
    assert {d["source_path"] for d in data["documents"]} == {p1}


def test_cli_note_document_gets_no_isbn_lookup(monkeypatch, tmp_path):
    p1 = _make_pdf(
        tmp_path / "synthetic_note.pdf",
        ["Synthetic Study Notes", "ISBN 978-7-111-00001-3", "Notes body text."],
    )
    note = {**_doc_entry(p1, "Synthetic Study Notes (Fake Author).pdf"), "source_kind": "note", "tags": ["笔记"]}
    plan_path = tmp_path / "kb_plan.json"
    plan_path.write_text(
        json.dumps(_plan({"tm_test": [note]}), ensure_ascii=False), encoding="utf-8"
    )
    out = tmp_path / "out"
    assert _run_cli_offline(monkeypatch, ["--plan", str(plan_path), "--out", str(out)]) == 0
    data = json.loads((out / "book_meta_candidates.json").read_text(encoding="utf-8"))
    entry = next(d for d in data["documents"] if d["source_path"] == p1)
    assert entry["kind"] == "note"
    text = json.dumps(entry, ensure_ascii=False)
    assert V13_A not in text
    assert "笔记" in text
    assert "Synthetic Study Notes" in text


def test_cli_missing_plan_fails_nonzero(monkeypatch, tmp_path):
    assert SCRIPT.is_file(), "scripts/book_meta_extract.py does not exist yet"
    missing = tmp_path / "no_such_plan.json"
    try:
        code = _run_cli_offline(monkeypatch, ["--plan", str(missing), "--out", str(tmp_path / "o")])
    except AssertionError:
        raise
    except Exception:
        return  # a clear exception is also a failure, not a silent success
    assert code != 0
