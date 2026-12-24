"""Offline merge, scoring, overrides, CLI, review page.

Offline only. An autouse guard fails any test that touches a real socket or constructs an httpx
client. A fake clock replaces time.monotonic and time.sleep (the real sleep is kept for the
loopback --serve check). Synthetic fixtures only, no LLM, no book text.
Imports of new names are lazy, so each test reports its own missing interface.

Required interface (fixed names):

1. deeptutor/services/rag/book_meta_merge.py
   normalize_title(s) -> str
   title_similarity(a, b) -> float                  # in [0, 1]
   author_match(a_list, b_list) -> float            # 1.0 overlap, 0.5 if either list empty, else 0
   edition_match(a, b) -> float                     # 1.0 equal or either missing, 0 if both differ
   score_book(cand_doc, ol_record) -> dict          # score, title_sim, author, edition,
                                                    # isbn_in_record, volume_conflict, decision
   score_paper(cand_doc, cr_record) -> dict         # score, title_sim, year, container, decision
   merge_document(cand_doc, *, ol_record=None, cr_record=None) -> dict
                                                    # source_path, kind, fields{...}, match, review,
                                                    # display_label
   apply_overrides(merged_docs, overrides) -> list

2. scripts/book_meta_merge.py --candidates <json> --lookup-result <json> --cache <sqlite>
       --out <dir> [--overrides <json>]
   writes <out>/book_meta.json (top key "documents"), <out>/review_queue.json,
   <out>/merge_report.md. Exit 0; exit 2 on CacheError.

3. scripts/book_meta_review_page.py --queue <review_queue.json> --out <dir> [--serve --port N]
   writes <out>/review.html (self-contained). --serve binds 127.0.0.1 only.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib
import json
import os
import re
import runpy
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MERGE_SCRIPT = ROOT / "scripts" / "book_meta_merge.py"
REVIEW_SCRIPT = ROOT / "scripts" / "book_meta_review_page.py"
_REAL_SLEEP = time.sleep

# Synthetic identifiers. ISBN-13 check digits verified. No real books.
ISBN_A = "9787111000013"
ISBN_B = "9787111000020"
DOI_1 = "10.1000/syn.2020.001"
DOI_2 = "10.5555/gate-c.002"

FIELD_KEYS = (
    "title", "subtitle", "authors", "edition", "publisher", "year", "isbn", "doi",
    "container_title", "volume", "issue", "pages",
)
ALLOWED_SOURCES = {"cip", "openlibrary", "crossref", "cn_first_page", "pdf_meta", "ocr", "filename", "text_layer"}
ALLOWED_CONFIDENCE = {"high", "medium", "low"}
ALLOWED_REVIEW = {
    "isbn_tie", "isbn_ambiguous_volume", "isbn_no_anchor", "cip_unparsed", "doi_uncertain",
    "cip_edition_conflict", "isbn_mismatch", "volume_conflict", "ol_low_score", "cr_low_score",
    "no_bibliographic_source", "book_doi_only",
}


def _merge():
    return importlib.import_module("deeptutor.services.rag.book_meta_merge")


def _lookup():
    return importlib.import_module("deeptutor.services.rag.book_meta_lookup")


class FakeClock:
    def __init__(self):
        self.now = 3000.0
        self.sleeps: list[float] = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    clk = FakeClock()
    monkeypatch.setattr(time, "monotonic", clk.monotonic)
    monkeypatch.setattr(time, "sleep", clk.sleep)
    return clk


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by the BOOK-META-C gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


@pytest.fixture(autouse=True)
def _no_http_client(monkeypatch):
    built: list = []

    def _boom(*args, **kwargs):
        built.append((args, kwargs))
        raise AssertionError("BOOK-META-C gate: an httpx client was constructed")

    monkeypatch.setattr(httpx, "Client", _boom)
    monkeypatch.setattr(httpx, "AsyncClient", _boom)
    monkeypatch.setattr(httpx, "HTTPTransport", _boom)
    yield built
    assert built == [], f"httpx client constructed: {built!r}"


# ---------------------------------------------------------------- synthetic fixtures


def _cip(title, *, authors=(), publisher=None, edition=None, year=None, isbn=ISBN_A):
    return {
        "title": title,
        "authors": list(authors),
        "authors_latin": [],
        "publisher": publisher,
        "edition": edition,
        "year": year,
        "isbn": isbn,
        "translators": [],
        "revisers": [],
        "authors_et_al": False,
        "translators_et_al": False,
        "title_edition": None,
        "unparsed": False,
        "edition_conflict": False,
        "page": 3,
        "source": "synthetic_cip",
        "confidence": "high",
    }


def _book_doc(title="Synthetic Alpha", *, path="synthetic/c-book.pdf", cip=None, pdf_title=None,
              ocr_title=None, volume=None, isbn=ISBN_A, review=(), doi=None):
    cands = {
        "filename_title": [{"value": title, "source": "filename", "confidence": "medium"}],
        "isbn": (
            [{"value": isbn, "source": "text_layer", "cip": cip is not None, "confidence": "high"}]
            if isbn else []
        ),
    }
    if cip is not None:
        cands["cip"] = [cip]
    if pdf_title:
        cands["pdf_title"] = [{"value": pdf_title, "source": "pdf_metadata", "confidence": "high"}]
    if ocr_title:
        cands["ocr_title"] = [{"value": ocr_title, "source": "ocr_doc_title", "confidence": "medium"}]
    return {
        "source_path": path,
        "kb": "kb_textbooks",
        "kind": "book",
        "source_kind": "textbook",
        "language": "en",
        "discipline": "math",
        "volume": volume,
        "isbn_primary": isbn,
        "isbn_alternates": [],
        "doi_primary": doi,
        "review": list(review),
        "candidates": cands,
    }


def _note_doc(title="Synthetic Notes Topic", *, path="synthetic/c-note.pdf"):
    return {
        "source_path": path,
        "kb": "tm_notes",
        "kind": "note",
        "source_kind": "note",
        "language": "zh",
        "discipline": "medicine",
        "review": [],
        "citation_label": title,
        "candidates": {"filename_title": [{"value": title, "source": "filename", "confidence": "medium"}]},
    }


def _paper_doc(title="Synthetic Paper Study", *, path="synthetic/c-paper.pdf", pdf_title=None,
               year=None, journal=None, language="en", doi=DOI_1, review=()):
    cands = {
        "filename_title": [{"value": title, "source": "filename", "confidence": "medium"}],
        "doi": [{"value": doi, "source": "text_layer", "page": 1, "labeled": True, "confidence": "high"}],
    }
    if pdf_title:
        cands["pdf_title"] = [{"value": pdf_title, "source": "pdf_metadata", "confidence": "high"}]
    if year:
        cands["filename_year"] = [{"value": year, "source": "filename", "confidence": "high"}]
    if journal:
        cands["journal_cn"] = [{
            "journal": journal, "year": None, "volume": "5", "issue": "2", "pages": "10-18",
            "source": "first_page", "confidence": "medium",
        }]
    return {
        "source_path": path,
        "kb": "kb_papers_a",
        "kind": "paper",
        "source_kind": "literature",
        "language": language,
        "discipline": "medicine",
        "volume": None,
        "isbn_primary": None,
        "isbn_alternates": [],
        "doi_primary": doi,
        "review": list(review),
        "candidates": cands,
    }


def _ol(title, *, subtitle=None, authors=(), publishers=("OL Synthetic Press",), publish_date="2020",
        edition_name=None, isbn=ISBN_A, mismatch=False):
    """Cache record shape for an Open Library hit (fields as lookup_isbn returns them)."""
    return {
        "status": "hit",
        "source": "openlibrary",
        "query_key": isbn,
        "title": title,
        "subtitle": subtitle,
        "authors": list(authors),
        "publishers": list(publishers),
        "publish_places": [],
        "publish_date": publish_date,
        "edition_name": edition_name,
        "by_statement": None,
        "number_of_pages": 300,
        "isbn_13": [isbn],
        "isbn_10": [],
        "isbn_mismatch": mismatch,
        "key": "/books/OL0000000M",
        "url": "https://openlibrary.org/books/OL0000000M",
        "raw": {},
    }


def _cr(title="Synthetic Paper Study", *, year=2020, container="Synthetic Journal", doi=DOI_1):
    """Cache record shape for a Crossref hit (fields as lookup_doi returns them)."""
    return {
        "status": "hit",
        "source": "crossref",
        "query_key": doi.lower(),
        "title": title,
        "subtitle": None,
        "container_title": container,
        "short_container_title": None,
        "authors": [{"family": "Doe", "given": "Jane"}],
        "editor": [],
        "issued_year": year,
        "issued_date_parts": [[year]],
        "volume": "12",
        "issue": "3",
        "page": "45-57",
        "article_number": None,
        "doi": doi,
        "type": "journal-article",
        "publisher": "Synthetic Publisher",
        "isbn": None,
        "issn": None,
        "language": "en",
        "raw": {},
    }


def _write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return path


def _seed_cache(tmp_path, *, ol=None, cr=None, name="cache.sqlite"):
    cache = _lookup().LookupCache(tmp_path / name)
    for isbn, rec in (ol or {}).items():
        cache.put("isbn", isbn, rec)
    for doi, rec in (cr or {}).items():
        cache.put("doi", doi, rec)
    cache.close()
    return tmp_path / name


def _per_document(docs, resolved_isbns):
    out = []
    for d in docs:
        isbn = d.get("isbn_primary")
        resolved = isbn if isbn in resolved_isbns else None
        out.append({
            "source_path": d["source_path"],
            "kb": d["kb"],
            "kind": d["kind"],
            "isbn": {
                "resolved": resolved,
                "status": "hit" if resolved else ("miss" if isbn else None),
                "chain": [{"isbn": isbn, "status": "hit" if resolved else "miss"}] if isbn else [],
            },
            "doi": {"doi": d.get("doi_primary"), "status": "hit" if d.get("doi_primary") else None},
        })
    return out


def _cli_inputs(tmp_path, *, d2_title="Synthetic Beta"):
    """Four documents: a book with CIP and accepted OL, a book with no source, a paper, a note."""
    d1 = _book_doc(
        "Synthetic Alpha", path="synthetic/c-book-1.pdf", isbn=ISBN_A,
        cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"], publisher="Cip Press",
                 edition="第2版", year="2019"),
    )
    d2 = _book_doc(d2_title, path="synthetic/c-book-2.pdf", isbn=ISBN_B)
    d3 = _paper_doc("Synthetic Paper Study", path="synthetic/c-paper-1.pdf", year="2020")
    d4 = _note_doc("Synthetic Notes Topic", path="synthetic/c-note-1.pdf")
    docs = [d1, d2, d3, d4]
    cands = _write_json(tmp_path / "candidates.json", {
        "schema": "book_meta_candidates", "version": "synthetic", "stage": "C-gate",
        "documents": docs,
    })
    cache = _seed_cache(
        tmp_path,
        ol={
            ISBN_A: _ol("Synthetic Alpha", authors=["Ada Synthetic"], publishers=("OL Synthetic Press",),
                        publish_date="2020", edition_name="2nd edition"),
            ISBN_B: {"status": "miss", "source": "openlibrary", "query_key": ISBN_B},
        },
        cr={DOI_1: _cr()},
    )
    lookup = _write_json(tmp_path / "lookup_result.json", {
        "stats": {"documents": len(docs)},
        "per_document": _per_document(docs, {ISBN_A}),
    })
    return {"candidates": cands, "lookup": lookup, "cache": cache, "out": tmp_path / "out"}


def _run_cli(script, args, capsys):
    if not script.exists():
        pytest.fail(f"missing script: {script.relative_to(ROOT)}")
    old_argv = sys.argv
    sys.argv = [str(script), *[str(a) for a in args]]
    code = 0
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        sys.argv = old_argv
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def _run_merge(inp, capsys, *, overrides=None):
    args = [
        "--candidates", inp["candidates"], "--lookup-result", inp["lookup"],
        "--cache", inp["cache"], "--out", inp["out"],
    ]
    if overrides is not None:
        args += ["--overrides", overrides]
    return _run_cli(MERGE_SCRIPT, args, capsys)


def _merged_queue(tmp_path, capsys, **kw):
    inp = _cli_inputs(tmp_path, **kw)
    code, log = _run_merge(inp, capsys)
    assert code == 0, log
    return str(inp["out"] / "review_queue.json")


# ---------------------------------------------------------------- normalize_title


def test_normalize_nfkc_casefold_and_spaces():
    m = _merge()
    assert m.normalize_title("Ｓｙｎｔｈｅｔｉｃ  ＡＬＰＨＡ   Book") == "synthetic alpha book"
    assert m.normalize_title("Straße") == "strasse"  # casefold, not lower


def test_normalize_drops_subtitle_and_bracketed_suffixes():
    m = _merge()
    assert m.normalize_title("Synthetic Alpha: Subtitle Words") == "synthetic alpha"
    assert m.normalize_title("合成数据库：副标题") == "合成数据库"
    assert m.normalize_title("Synthetic Alpha——Subtitle") == "synthetic alpha"
    assert m.normalize_title("Synthetic Alpha - Subtitle") == "synthetic alpha"
    assert m.normalize_title("合成书名（第二版）") == "合成书名"
    assert m.normalize_title("Synthetic Alpha (2nd ed.)") == "synthetic alpha"
    assert m.normalize_title("书名【上册】") == "书名"
    assert m.normalize_title("Synthetic Alpha [Draft]") == "synthetic alpha"


def test_normalize_strips_punctuation_and_handles_empty():
    m = _merge()
    assert m.normalize_title("Hello,   World!") == "hello world"
    assert m.normalize_title("") == ""
    assert m.normalize_title("   ") == ""


# ---------------------------------------------------------------- title_similarity


def test_title_similarity_identical_and_empty_side():
    m = _merge()
    assert m.title_similarity("Synthetic Alpha", "Synthetic Alpha") == pytest.approx(1.0)
    assert m.title_similarity("", "Synthetic Alpha") == 0.0
    assert m.title_similarity("Synthetic Alpha", "") == 0.0
    assert m.title_similarity("", "") == 0.0


def test_title_similarity_latin_token_jaccard_symmetric_and_bounded():
    m = _merge()
    assert m.title_similarity("alpha beta gamma", "alpha beta") == pytest.approx(2 / 3)
    assert m.title_similarity("alpha beta", "alpha beta gamma") == pytest.approx(2 / 3)
    assert m.title_similarity("alpha beta", "gamma delta") == 0.0
    v = m.title_similarity("alpha beta gamma", "alpha delta")
    assert 0.0 <= v <= 1.0


def test_title_similarity_cjk_bigram_dice_and_single_char():
    m = _merge()
    # bigrams: {合成, 成数, 数据, 据库} vs {合成, 成数, 数据, 据库, 库系, 系统}; Dice = 2*4/(4+6)
    assert m.title_similarity("合成数据库", "合成数据库系统") == pytest.approx(0.8)
    assert m.title_similarity("库", "库") == pytest.approx(1.0)
    assert m.title_similarity("库", "据") == 0.0
    assert m.title_similarity("合成数据库", "data base") == 0.0  # CJK side uses the bigram path


# ---------------------------------------------------------------- author_match


def test_author_match_latin_surname_is_last_token_casefolded():
    m = _merge()
    assert m.author_match(["Ada Synthetic"], ["B. SYNTHETIC"]) == 1.0
    assert m.author_match(["Jane Q Doe"], ["John Doe"]) == 1.0
    assert m.author_match(["Ada Synthetic"], ["Bob Other"]) == 0.0


def test_author_match_cjk_strips_role_words_and_spaces():
    m = _merge()
    assert m.author_match(["张三 主编"], ["张三"]) == 1.0
    assert m.author_match(["李四编著"], ["李四 译"]) == 1.0
    assert m.author_match(["张三"], ["李四"]) == 0.0


def test_author_match_empty_list_is_half():
    m = _merge()
    assert m.author_match([], ["Bob Other"]) == 0.5
    assert m.author_match(["Bob Other"], []) == 0.5
    assert m.author_match([], []) == 0.5


# ---------------------------------------------------------------- edition_match


def test_edition_match_parses_all_forms_and_differs_to_zero():
    m = _merge()
    assert m.edition_match("2nd edition", "第二版") == 1.0
    assert m.edition_match("第3版", "3rd ed.") == 1.0
    assert m.edition_match("10th edition", "第十版") == 1.0
    assert m.edition_match("第二版", "第十版") == 0.0


def test_edition_match_missing_side_is_one():
    m = _merge()
    assert m.edition_match(None, "第3版") == 1.0
    assert m.edition_match("", "2nd edition") == 1.0
    assert m.edition_match(None, None) == 1.0


# ---------------------------------------------------------------- score_book


def test_score_book_full_match_accepts_and_subtitle_joins_title():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"]))
    r = m.score_book(doc, _ol("Synthetic Alpha", authors=["Ada Synthetic"]))
    assert r["title_sim"] == pytest.approx(1.0)
    assert r["author"] == pytest.approx(1.0)
    assert r["edition"] == pytest.approx(1.0)
    assert r["score"] == pytest.approx(1.0)
    assert r["isbn_in_record"] is True
    assert r["volume_conflict"] is False
    assert r["decision"] == "accept"
    # title_sim takes the max over (title) and (title + " " + subtitle)
    r2 = m.score_book(doc, _ol("Synthetic", subtitle="Alpha", authors=["Ada Synthetic"]))
    assert r2["title_sim"] == pytest.approx(1.0)


def test_score_book_accepts_at_exactly_0_6():
    m = _merge()
    # title exact (0.6), authors disjoint (0), editions 3 vs 4 differ (0): score 0.6
    doc = _book_doc("Synthetic Alpha", cip=_cip("Synthetic Alpha", authors=["Bob Other"], edition="第3版"))
    r = m.score_book(doc, _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="4th edition"))
    assert r["score"] == pytest.approx(0.6)
    assert r["decision"] == "accept"


def test_score_book_review_band_between_0_35_and_0_6():
    m = _merge()
    # title Jaccard 2/4 = 0.5 (0.3), authors disjoint (0), edition missing (0.15): score 0.45
    doc = _book_doc("Synthetic Alpha Beta Gamma",
                    cip=_cip("Synthetic Alpha Beta Gamma", authors=["Bob Other"]))
    r = m.score_book(doc, _ol("Synthetic Alpha", authors=["Ada Synthetic"]))
    assert r["score"] == pytest.approx(0.45)
    assert r["decision"] == "review"


def test_score_book_rejects_low_score():
    m = _merge()
    doc = _book_doc("Completely Different Words",
                    cip=_cip("Completely Different Words", authors=["Bob Other"], edition="第3版"))
    r = m.score_book(doc, _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="2nd edition"))
    assert r["score"] == pytest.approx(0.0)
    assert r["decision"] == "reject"


def test_score_book_isbn_mismatch_forces_review():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"]))
    r = m.score_book(doc, _ol("Synthetic Alpha", authors=["Ada Synthetic"], mismatch=True))
    assert r["score"] == pytest.approx(1.0)
    assert r["isbn_in_record"] is False
    assert r["decision"] == "review"


def test_score_book_volume_conflict_rule():
    m = _merge()
    cip = _cip("Synthetic Alpha", authors=["Ada Synthetic"])
    # candidate volume 3, record says 第2册: conflict, forced review although the score is 1.0
    r = m.score_book(_book_doc("Synthetic Alpha", volume="3", cip=cip),
                     _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="第2册"))
    assert r["volume_conflict"] is True
    assert r["decision"] == "review"
    # same volume number, or no candidate volume: no conflict, accept
    same = m.score_book(_book_doc("Synthetic Alpha", volume="3", cip=cip),
                        _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="Vol. 3"))
    assert same["volume_conflict"] is False
    assert same["decision"] == "accept"
    none = m.score_book(_book_doc("Synthetic Alpha", volume=None, cip=cip),
                        _ol("Synthetic Alpha", authors=["Ada Synthetic"], edition_name="第2册"))
    assert none["volume_conflict"] is False
    assert none["decision"] == "accept"


# ---------------------------------------------------------------- score_paper


def test_score_paper_accept_and_year_rule():
    m = _merge()
    doc = _paper_doc("Synthetic Paper Study", year="2020")
    # title 1 (0.7), year 1 (0.15), container 0.5 with no first-page journal name (0.075): 0.925
    r = m.score_paper(doc, _cr("Synthetic Paper Study", year=2020))
    assert r["score"] == pytest.approx(0.925)
    assert r["decision"] == "accept"
    assert m.score_paper(_paper_doc("Synthetic Paper Study", year="2021"),
                         _cr(year=2020))["year"] == pytest.approx(1.0)  # |delta| = 1
    assert m.score_paper(_paper_doc("Synthetic Paper Study", year="2022"),
                         _cr(year=2020))["year"] == pytest.approx(0.0)  # |delta| = 2
    assert m.score_paper(_paper_doc("Synthetic Paper Study", year=None),
                         _cr(year=2020))["year"] == pytest.approx(0.5)  # missing side


def test_score_paper_review_band_and_reject_band():
    m = _merge()
    # title Jaccard 3/6 = 0.5 (0.35), year 1 (0.15), container 0.5 (0.075): 0.575
    r = m.score_paper(_paper_doc("Synthetic Paper Study Alpha Beta Gamma", year="2020"),
                      _cr("Synthetic Paper Study", year=2020))
    assert r["score"] == pytest.approx(0.575)
    assert r["decision"] == "review"
    # title 0, year 0 (delta 30), container 0.5: 0.075
    low = m.score_paper(_paper_doc("Other Words Here", year="1990"),
                        _cr("Synthetic Paper Study", year=2020))
    assert low["score"] == pytest.approx(0.075)
    assert low["decision"] == "reject"


def test_score_paper_container_term_follows_first_page_journal():
    m = _merge()
    doc = _paper_doc("合成论文研究", year="2020", journal="合成学报", language="zh")
    match = m.score_paper(doc, _cr("合成论文研究", year=2020, container="合成学报"))
    other = m.score_paper(doc, _cr("合成论文研究", year=2020, container="其他期刊名"))
    assert match["container"] == pytest.approx(1.0)
    assert other["container"] == pytest.approx(0.0)
    assert match["score"] - other["score"] == pytest.approx(0.15)
    assert match["decision"] == "accept"


# ---------------------------------------------------------------- merge_document


def test_merge_book_cip_beats_accepted_openlibrary():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"],
                                                publisher="Cip Press", edition="第3版", year="2019"))
    ol = _ol("Synthetic Alpha", authors=["Ada Synthetic"], publishers=("OL Synthetic Press",),
             publish_date="2020", edition_name="2nd edition")
    out = m.merge_document(doc, ol_record=ol)
    f = out["fields"]
    assert f["title"]["source"] == "cip"
    assert f["publisher"]["value"] == "Cip Press" and f["publisher"]["source"] == "cip"
    assert str(f["year"]["value"]) == "2019" and f["year"]["source"] == "cip"
    assert f["edition"]["source"] == "cip"
    assert out["match"]["decision"] == "accept"
    assert out["review"] == []


def test_merge_book_accepted_openlibrary_fills_when_no_cip():
    m = _merge()
    doc = _book_doc("Synthetic Alpha")
    ol = _ol("Synthetic Alpha", authors=["Ada Synthetic"], publishers=("OL Synthetic Press",),
             publish_date="2020", edition_name="2nd edition")
    out = m.merge_document(doc, ol_record=ol)
    f = out["fields"]
    assert out["match"]["decision"] == "accept"
    assert f["title"]["source"] == "openlibrary"
    assert f["publisher"]["value"] == "OL Synthetic Press" and f["publisher"]["source"] == "openlibrary"
    assert str(f["year"]["value"]) == "2020" and f["year"]["source"] == "openlibrary"
    assert f["edition"]["source"] == "openlibrary"
    assert out["review"] == []


def test_merge_openlibrary_review_falls_through_with_reason():
    m = _merge()
    doc = _book_doc("Synthetic Alpha Beta Gamma", pdf_title="Synthetic Alpha Beta Gamma")
    ol = _ol("Synthetic Alpha", authors=["Ada Synthetic"], publishers=("OL Synthetic Press",),
             publish_date="2020", edition_name=None)
    out = m.merge_document(doc, ol_record=ol)
    f = out["fields"]
    assert out["match"]["decision"] == "review"
    assert "ol_low_score" in out["review"]
    assert "no_bibliographic_source" in out["review"]
    assert f["title"]["source"] == "pdf_meta"
    assert f["title"]["value"] == "Synthetic Alpha Beta Gamma"
    assert f["publisher"]["value"] is None  # never taken from a review-band record


def test_merge_openlibrary_reject_ignored_and_stage_a_reasons_carried():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", review=["isbn_tie"])
    ol = _ol("Completely Different Words", authors=["Zed Nobody"], publish_date="2020")
    out = m.merge_document(doc, ol_record=ol)
    f = out["fields"]
    assert out["match"]["decision"] == "reject"
    assert f["title"]["source"] == "filename"
    assert f["title"]["value"] == "Synthetic Alpha"
    assert f["publisher"]["value"] is None
    assert "isbn_tie" in out["review"]
    assert "no_bibliographic_source" in out["review"]
    assert "ol_low_score" not in out["review"]


def test_merge_doi_only_book_is_flagged():
    m = _merge()
    doc = _book_doc("Synthetic Alpha", isbn=None, doi=DOI_2)
    out = m.merge_document(doc)
    assert "book_doi_only" in out["review"]
    assert out["fields"]["isbn"]["value"] is None


def test_merge_note_has_label_and_no_lookup():
    m = _merge()
    out = m.merge_document(_note_doc("Synthetic Notes Topic"),
                           ol_record=_ol("Synthetic Other Title", authors=["Ada Synthetic"]))
    assert out["kind"] == "note"
    assert out["match"] is None
    assert out["review"] == []
    assert out["display_label"] == "Synthetic Notes Topic（笔记）"
    assert out["fields"]["title"]["value"] == "Synthetic Notes Topic"
    assert out["fields"]["title"]["source"] == "filename"
    assert out["fields"]["publisher"]["value"] is None


def test_merge_paper_crossref_accept_supplies_bibliographic_fields():
    m = _merge()
    doc = _paper_doc("Synthetic Paper Study", pdf_title="Synthetic Paper Study", year="2020")
    out = m.merge_document(doc, cr_record=_cr("Synthetic Paper Study", year=2020))
    f = out["fields"]
    assert out["match"]["decision"] == "accept"
    assert f["title"]["source"] == "crossref"
    assert f["container_title"]["value"] == "Synthetic Journal"
    assert f["container_title"]["source"] == "crossref"
    assert str(f["volume"]["value"]) == "12"
    assert str(f["issue"]["value"]) == "3"
    assert str(f["pages"]["value"]) == "45-57"
    assert f["doi"]["value"] == DOI_1
    assert out["review"] == []


def test_merge_paper_crossref_review_falls_back_to_pdf_title():
    m = _merge()
    doc = _paper_doc("Synthetic Paper Study Alpha Beta Gamma",
                     pdf_title="Synthetic Paper Study Alpha Beta Gamma", year="2020")
    out = m.merge_document(doc, cr_record=_cr("Synthetic Paper Study", year=2020))
    f = out["fields"]
    assert out["match"]["decision"] == "review"
    assert "cr_low_score" in out["review"]
    assert f["title"]["source"] == "pdf_meta"
    assert f["container_title"]["value"] is None


def test_merge_output_shape_and_allowed_values():
    m = _merge()
    docs = [
        m.merge_document(
            _book_doc("Synthetic Alpha", cip=_cip("Synthetic Alpha", authors=["Ada Synthetic"],
                                                  publisher="Cip Press")),
            ol_record=_ol("Synthetic Alpha", authors=["Ada Synthetic"]),
        ),
        m.merge_document(_paper_doc("Synthetic Paper Study", year="2020"), cr_record=_cr(year=2020)),
        m.merge_document(_note_doc("Synthetic Notes Topic")),
        m.merge_document(_book_doc("Synthetic Beta", review=["isbn_tie"])),
    ]
    for out in docs:
        assert set(out) >= {"source_path", "kind", "fields", "match", "review", "display_label"}
        assert set(out["fields"]) >= set(FIELD_KEYS)
        assert isinstance(out["display_label"], str)
        assert set(out["review"]) <= ALLOWED_REVIEW
        for name, cell in out["fields"].items():
            assert set(cell) >= {"value", "source", "confidence"}, name
            if cell["value"] is not None:
                assert cell["source"] in ALLOWED_SOURCES, name
                assert cell["confidence"] in ALLOWED_CONFIDENCE, name
        if out["match"] is not None:
            assert out["match"]["decision"] in {"accept", "review", "reject"}


# ---------------------------------------------------------------- apply_overrides


def test_overrides_set_user_field_and_keep_review_without_accept():
    m = _merge()
    a = m.merge_document(_book_doc("Synthetic Beta", path="synthetic/o-a.pdf"))
    b = m.merge_document(_book_doc("Synthetic Gamma", path="synthetic/o-b.pdf",
                                   cip=_cip("Synthetic Gamma", authors=["Ada Synthetic"])))
    out = m.apply_overrides([a, b], {"synthetic/o-a.pdf": {"title": "Synthetic Override Title"}})
    assert len(out) == 2
    first = out[0]
    assert first["source_path"] == "synthetic/o-a.pdf"
    assert first["fields"]["title"]["value"] == "Synthetic Override Title"
    assert first["fields"]["title"]["source"] == "user"
    assert first["fields"]["title"]["confidence"] == "high"
    assert first["review"] == a["review"]  # no accept: review untouched
    assert "accept" not in first["fields"]
    assert out[1] == b


def test_overrides_accept_clears_review_only_for_that_document():
    m = _merge()
    a = m.merge_document(_book_doc("Synthetic Beta", path="synthetic/o-a.pdf"))
    b = m.merge_document(_book_doc("Synthetic Gamma", path="synthetic/o-b.pdf"))
    assert a["review"] and b["review"]
    out = m.apply_overrides([a, b], {"synthetic/o-a.pdf": {"publisher": "Override Press", "accept": True}})
    assert out[0]["review"] == []
    assert out[0]["fields"]["publisher"]["value"] == "Override Press"
    assert out[0]["fields"]["publisher"]["source"] == "user"
    assert out[1] == b


# ---------------------------------------------------------------- CLI: merge


def test_cli_writes_three_outputs(tmp_path, capsys):
    inp = _cli_inputs(tmp_path)
    code, log = _run_merge(inp, capsys)
    assert code == 0, log
    book_meta = json.loads((inp["out"] / "book_meta.json").read_text(encoding="utf-8"))
    assert len(book_meta["documents"]) == 4
    assert {d["source_path"] for d in book_meta["documents"]} == {
        "synthetic/c-book-1.pdf", "synthetic/c-book-2.pdf",
        "synthetic/c-paper-1.pdf", "synthetic/c-note-1.pdf",
    }
    assert (inp["out"] / "review_queue.json").exists()
    report = (inp["out"] / "merge_report.md").read_text(encoding="utf-8")
    assert "no_bibliographic_source" in report


def test_cli_review_queue_holds_only_documents_with_reasons_and_overrides_clear_it(tmp_path, capsys):
    inp = _cli_inputs(tmp_path)
    code, log = _run_merge(inp, capsys)
    assert code == 0, log
    queue = json.loads((inp["out"] / "review_queue.json").read_text(encoding="utf-8"))
    items = queue["items"] if isinstance(queue, dict) and "items" in queue else queue
    paths = [it["source_path"] for it in items]
    assert paths == ["synthetic/c-book-2.pdf"]
    assert all(it["review"] for it in items)

    ov = _write_json(tmp_path / "overrides.json", {
        "synthetic/c-book-2.pdf": {"title": "Synthetic Override", "accept": True},
    })
    code, log = _run_merge(inp, capsys, overrides=ov)
    assert code == 0, log
    queue2 = json.loads((inp["out"] / "review_queue.json").read_text(encoding="utf-8"))
    items2 = queue2["items"] if isinstance(queue2, dict) and "items" in queue2 else queue2
    assert items2 == []
    book_meta = json.loads((inp["out"] / "book_meta.json").read_text(encoding="utf-8"))
    d2 = next(d for d in book_meta["documents"] if d["source_path"] == "synthetic/c-book-2.pdf")
    assert d2["fields"]["title"]["source"] == "user"
    assert d2["review"] == []


def test_cli_exit_2_on_cache_error(tmp_path, capsys):
    inp = _cli_inputs(tmp_path)
    bad = tmp_path / "bad_cache.sqlite"
    bad.write_bytes(b"this is not a sqlite database\n" * 40)
    code, _ = _run_cli(MERGE_SCRIPT, [
        "--candidates", inp["candidates"], "--lookup-result", inp["lookup"],
        "--cache", bad, "--out", inp["out"],
    ], capsys)
    assert code == 2


def test_cli_runs_offline_and_exits_zero(tmp_path, capsys):
    # The autouse guards fail the test if any socket or httpx client is touched.
    inp = _cli_inputs(tmp_path)
    code, log = _run_merge(inp, capsys)
    assert code == 0, log


# ---------------------------------------------------------------- review page


def _env():
    env = dict(os.environ)
    env.update({
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "PYTHONPATH": str(ROOT),
    })
    return env


def _listening_ips(port):
    """Local IP hex strings with a LISTEN socket on the port (Linux /proc, no connect)."""
    found = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(name).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            cols = line.split()
            ip_hex, port_hex = cols[1].split(":")
            if cols[3] == "0A" and int(port_hex, 16) == port:
                found.add(ip_hex)
    return found


def test_review_page_writes_self_contained_html(tmp_path, capsys):
    queue = _merged_queue(tmp_path, capsys)
    out = tmp_path / "page"
    code, log = _run_cli(REVIEW_SCRIPT, ["--queue", queue, "--out", out], capsys)
    assert code == 0, log
    html = (out / "review.html").read_text(encoding="utf-8")
    low = html.lower()
    assert "<button" in low
    assert "<input" in low or "<textarea" in low
    assert "synthetic/c-book-2.pdf" in html
    assert "Synthetic Beta" in html
    assert not re.search(r"""(src|href)\s*=\s*["']?\s*https?://""", html, re.IGNORECASE)
    assert not re.search(r"<link\b", low)
    assert not re.search(r"url\(\s*['\"]?https?://", low)
    assert "@import" not in low


def test_review_page_escapes_document_text(tmp_path, capsys):
    queue = _merged_queue(tmp_path, capsys, d2_title="<img src=x onerror=alert(1)>Synthetic Beta")
    out = tmp_path / "page"
    code, log = _run_cli(REVIEW_SCRIPT, ["--queue", queue, "--out", out], capsys)
    assert code == 0, log
    html = (out / "review.html").read_text(encoding="utf-8")
    assert "<img" not in html.lower()


def test_review_page_serve_binds_loopback_only(tmp_path, capsys):
    if not REVIEW_SCRIPT.exists():
        pytest.fail(f"missing script: {REVIEW_SCRIPT.relative_to(ROOT)}")
    src = REVIEW_SCRIPT.read_text(encoding="utf-8")
    assert "127.0.0.1" in src
    assert "0.0.0.0" not in src
    queue = _merged_queue(tmp_path, capsys)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:  # bind only, no connect
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, str(REVIEW_SCRIPT), "--queue", queue, "--out", str(tmp_path / "page"),
         "--serve", "--port", str(port)],
        env=_env(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        found: set = set()
        for _ in range(200):
            found = _listening_ips(port)
            if found or proc.poll() is not None:
                break
            _REAL_SLEEP(0.05)
        assert proc.poll() is None, "review page server exited"
        assert "0100007F" in found, f"no 127.0.0.1 listener on {port}: {found!r}"
        assert found <= {"0100007F", "00000000000000000000000001000000"}, found
    finally:
        proc.terminate()
        proc.wait(timeout=10)
