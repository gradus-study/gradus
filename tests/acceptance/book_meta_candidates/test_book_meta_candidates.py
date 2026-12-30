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

import importlib
from pathlib import Path
import socket
import sys
import threading

import pytest

from tests._support.network import offline_network_guard

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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


# ---------------------------------------------------------------- offline network guard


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

    with offline_network_guard(monkeypatch, message="network access attempted") as attempts:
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
    assert [call[0][:1] for call in attempts] == [
        ("synthetic.example",),
        ("synthetic-child.example",),
    ]
