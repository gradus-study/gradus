"""ISBN and DOI lookups with a persistent cache.

Synthetic responses through httpx.MockTransport only. An autouse guard fails any test that
touches a real socket. Fake clock replaces time.monotonic and time.sleep. No LLM, no book text.
Imports of new names are lazy, so each test reports its own missing interface.

Required interface (fixed names):

1. deeptutor/services/rag/book_meta_lookup.py
   LookupCache(path)
       get(kind, key) -> dict | None
       put(kind, key, record) -> None
       kind in {"isbn", "doi"}. Keys normalised: ISBN-13 digits (ISBN-10 converted), DOI lowercase.
       record is a dict whose "status" is "hit" | "miss" | "error". The cache stores it as JSON,
       adds "fetched_at" (ISO 8601) when absent, and get returns the stored dict.
   OpenLibraryClient(transport=None, *, base_url="https://openlibrary.org", min_interval=1.0,
                     max_retries=3, user_agent=...)
       lookup_isbn(isbn) -> dict | None
   CrossrefClient(transport=None, *, base_url="https://api.crossref.org", min_interval=0.5,
                  max_retries=3, user_agent=...)
       lookup_doi(doi) -> dict | None
   lookup_all(candidates, *, cache, ol, cr, refresh=False, limit=None) -> dict

2. scripts/book_meta_lookup.py --candidates <json> --cache <sqlite> [--refresh] [--limit N] [--dry-run]
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib
import json
import re
import runpy
import socket
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

from deeptutor.services.rag.book_meta_lookup import LookupFailed

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCRIPT = ROOT / "scripts" / "book_meta_lookup.py"

# Synthetic identifiers. ISBN-13 check digits verified. No real books.
ISBN_A = "9787111000013"
ISBN_B = "9787111000020"
ISBN_C = "9787543000179"
ISBN_D = "9787111000051"  # the ISBN-10 form is 7-111-00005-6
DOI_1 = "10.1000/syn.2020.001"
DOI_2 = "10.5555/gate-b.002"


def _mod():
    return importlib.import_module("deeptutor.services.rag.book_meta_lookup")


class FakeClock:
    def __init__(self):
        self.now = 1000.0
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
        raise OSError("network blocked by the BOOK-META-B gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


class Recorder:
    """MockTransport handler that records every request and answers with a responder."""

    def __init__(self, responder):
        self.responder = responder
        self.requests: list[httpx.Request] = []
        self.times: list[float] = []

    def __call__(self, request):
        self.requests.append(request)
        return self.responder(request)


def _isbn_param(req):
    return req.url.params["bibkeys"].split(":", 1)[1]


def _ol_payload(isbn):
    return {
        f"ISBN:{isbn}": {
            "title": "Synthetic Title Alpha",
            "subtitle": "Synthetic Subtitle",
            "authors": [{"name": "Ada Synthetic"}],
            "publishers": [{"name": "Synthetic Press"}],
            "publish_date": "2020",
            "edition_name": "2nd edition",
            "number_of_pages": 321,
            "isbn_13": [isbn],
            "isbn_10": [],
            "url": "https://openlibrary.org/books/OL0000000M",
        }
    }


def _ol_responder(known):
    """Known ISBNs get a record; unknown ones get the empty object OpenLibrary returns."""

    def handler(req):
        isbn = _isbn_param(req)
        if isbn in known:
            return httpx.Response(200, json=_ol_payload(isbn))
        return httpx.Response(200, json={})

    return handler


def _cr_message(doi):
    return {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": doi,
            "title": ["Synthetic Crossref Title"],
            "container-title": ["Synthetic Journal"],
            "author": [{"family": "Doe", "given": "Jane", "sequence": "first"}],
            "issued": {"date-parts": [[2020, 5, 1]]},
            "volume": "12",
            "issue": "3",
            "page": "45-57",
            "type": "journal-article",
            "publisher": "Synthetic Publisher",
        },
    }


def _cr_responder(known):
    known_lower = {k.lower() for k in known}

    def handler(req):
        doi = unquote(req.url.path)[len("/works/"):]
        if doi.lower() in known_lower:
            return httpx.Response(200, json=_cr_message(doi))
        return httpx.Response(404, json={"status": "error"})

    return handler


def _cache(tmp_path, name="cache.sqlite"):
    return _mod().LookupCache(tmp_path / name)


def _book(isbn, *, alternates=(), kind="book", language="en"):
    return {
        "source_path": f"synthetic/{isbn}.pdf",
        "kb": "kb_textbooks",
        "kind": kind,
        "language": language,
        "isbn_primary": isbn,
        "isbn_alternates": [
            {"isbn": a, "qualifier": None, "reason": "format_alternate"} for a in alternates
        ],
        "doi_primary": None,
    }


def _paper(doi, *, language="en"):
    return {
        "source_path": "synthetic/paper.pdf",
        "kb": "kb_papers_a",
        "kind": "paper",
        "language": language,
        "isbn_primary": None,
        "isbn_alternates": [],
        "doi_primary": doi,
    }


def _note(isbn=None):
    return {
        "source_path": "synthetic/note.md",
        "kb": "kb_textbooks",
        "kind": "note",
        "language": "en",
        "isbn_primary": isbn,
        "isbn_alternates": [],
        "doi_primary": None,
    }


def _cands(docs):
    return {"schema": "book_meta_candidates", "version": 1, "documents": docs}


def _lookup(cands, cache, ol_rec, cr_rec, **kw):
    mod = _mod()
    ol = mod.OpenLibraryClient(
        transport=httpx.MockTransport(ol_rec), min_interval=0.0, max_retries=0
    )
    cr = mod.CrossrefClient(
        transport=httpx.MockTransport(cr_rec), min_interval=0.0, max_retries=0
    )
    return mod.lookup_all(cands, cache=cache, ol=ol, cr=cr, **kw)


# ---------------------------------------------------------------- LookupCache (8)


def test_cache_miss_returns_none(tmp_path):
    assert _cache(tmp_path).get("isbn", ISBN_A) is None


def test_cache_round_trip_keeps_status_and_fields(tmp_path):
    c = _cache(tmp_path)
    c.put("isbn", ISBN_A, {"status": "hit", "title": "Synthetic Title Alpha"})
    rec = c.get("isbn", ISBN_A)
    assert rec is not None
    assert rec["status"] == "hit"
    assert rec["title"] == "Synthetic Title Alpha"


def test_cache_fetched_at_is_iso(tmp_path):
    c = _cache(tmp_path)
    c.put("doi", DOI_1, {"status": "miss"})
    rec = c.get("doi", DOI_1)
    assert rec is not None
    datetime.fromisoformat(rec["fetched_at"])  # raises if not ISO 8601


def test_cache_isbn_keys_normalised(tmp_path):
    c = _cache(tmp_path)
    c.put("isbn", "978-7-111-00001-3", {"status": "hit", "title": "X"})
    assert c.get("isbn", ISBN_A)["title"] == "X"
    assert c.get("isbn", "9787111000013")["title"] == "X"
    c.put("isbn", "7-111-00005-6", {"status": "miss"})  # ISBN-10 form of ISBN_D
    assert c.get("isbn", ISBN_D)["status"] == "miss"


def test_cache_doi_key_lowercased(tmp_path):
    c = _cache(tmp_path)
    c.put("doi", "10.1000/ABC.def", {"status": "hit", "title": "Y"})
    rec = c.get("doi", "10.1000/abc.def")
    assert rec is not None
    assert rec["title"] == "Y"


def test_cache_kinds_are_separate(tmp_path):
    c = _cache(tmp_path)
    c.put("isbn", ISBN_A, {"status": "hit"})
    assert c.get("doi", ISBN_A) is None


def test_cache_persists_across_instances(tmp_path):
    path = tmp_path / "persist.sqlite"
    _mod().LookupCache(path).put("doi", DOI_2, {"status": "hit", "title": "Z"})
    rec = _mod().LookupCache(path).get("doi", DOI_2)
    assert rec is not None
    assert rec["status"] == "hit"


def test_cache_stores_error_then_overwrites(tmp_path):
    c = _cache(tmp_path)
    c.put("isbn", ISBN_B, {"status": "error"})
    assert c.get("isbn", ISBN_B)["status"] == "error"
    c.put("isbn", ISBN_B, {"status": "hit", "title": "Later"})
    assert c.get("isbn", ISBN_B)["status"] == "hit"


# ---------------------------------------------------------------- OpenLibraryClient (8)


def _ol(transport, **kw):
    kw.setdefault("min_interval", 0.0)
    kw.setdefault("max_retries", 3)
    return _mod().OpenLibraryClient(transport=transport, **kw)


def test_ol_request_is_isbn_only_get():
    rec = Recorder(_ol_responder({ISBN_A}))
    _ol(httpx.MockTransport(rec)).lookup_isbn(ISBN_A)
    assert len(rec.requests) == 1
    req = rec.requests[0]
    assert req.method == "GET"
    assert req.url.host == "openlibrary.org"
    assert req.url.path == "/api/books"
    assert dict(req.url.params) == {"bibkeys": f"ISBN:{ISBN_A}", "format": "json", "jscmd": "data"}
    assert req.content == b""


def test_ol_parses_record_fields():
    rec = Recorder(_ol_responder({ISBN_A}))
    res = _ol(httpx.MockTransport(rec)).lookup_isbn(ISBN_A)
    assert res is not None
    dumped = json.dumps(res, ensure_ascii=False)
    assert "Synthetic Title Alpha" in dumped
    assert "Ada Synthetic" in dumped
    assert "Synthetic Press" in dumped
    assert "2020" in dumped
    assert int(res["number_of_pages"]) == 321
    assert ISBN_A in json.dumps(res["isbn_13"])
    assert "OL0000000M" in dumped


def test_ol_empty_payload_is_none():
    rec = Recorder(lambda req: httpx.Response(200, json={}))
    assert _ol(httpx.MockTransport(rec)).lookup_isbn(ISBN_A) is None


def test_ol_404_is_none():
    rec = Recorder(lambda req: httpx.Response(404, json={}))
    assert _ol(httpx.MockTransport(rec)).lookup_isbn(ISBN_A) is None


def test_ol_retries_429_then_succeeds(clock):
    answers = iter([httpx.Response(429), httpx.Response(200, json=_ol_payload(ISBN_A))])
    rec = Recorder(lambda req: next(answers))
    res = _ol(httpx.MockTransport(rec)).lookup_isbn(ISBN_A)
    assert res is not None
    assert len(rec.requests) == 2
    assert sum(clock.sleeps) > 0  # backoff sleeps through the fake clock


def test_ol_gives_up_after_max_retries():
    rec = Recorder(lambda req: httpx.Response(503))
    with pytest.raises(LookupFailed, match="HTTP 503"):
        _ol(httpx.MockTransport(rec), max_retries=2).lookup_isbn(ISBN_A)
    assert len(rec.requests) == 3  # one attempt plus two retries


def test_ol_min_interval_between_requests(clock):
    rec = Recorder(_ol_responder({ISBN_A, ISBN_B}))

    def timed(req):
        rec.times.append(clock.now)
        return rec(req)

    client = _ol(httpx.MockTransport(timed), min_interval=1.0)
    client.lookup_isbn(ISBN_A)
    client.lookup_isbn(ISBN_B)
    assert len(rec.times) == 2
    assert rec.times[1] - rec.times[0] >= 1.0 - 1e-9


def test_ol_default_user_agent_has_no_email():
    rec = Recorder(_ol_responder({ISBN_A}))
    _mod().OpenLibraryClient(
        transport=httpx.MockTransport(rec), min_interval=0.0, max_retries=0
    ).lookup_isbn(ISBN_A)
    ua = rec.requests[0].headers["user-agent"]
    assert ua.strip()
    assert "@" not in ua
    assert "mailto" not in ua.lower()


# ---------------------------------------------------------------- CrossrefClient (7)


def _cr(transport, **kw):
    kw.setdefault("min_interval", 0.0)
    kw.setdefault("max_retries", 3)
    return _mod().CrossrefClient(transport=transport, **kw)


def test_cr_request_is_doi_path_only():
    rec = Recorder(_cr_responder({DOI_1}))
    _cr(httpx.MockTransport(rec)).lookup_doi(DOI_1)
    assert len(rec.requests) == 1
    req = rec.requests[0]
    assert req.method == "GET"
    assert req.url.host == "api.crossref.org"
    assert unquote(req.url.path) == f"/works/{DOI_1}"
    assert req.url.query == b""
    assert req.content == b""


def test_cr_parses_record_fields():
    rec = Recorder(_cr_responder({DOI_1}))
    res = _cr(httpx.MockTransport(rec)).lookup_doi(DOI_1)
    assert res is not None
    dumped = json.dumps(res, ensure_ascii=False)
    assert "Synthetic Crossref Title" in dumped
    assert "Synthetic Journal" in dumped
    assert "Synthetic Publisher" in dumped
    assert res["authors"][0]["family"] == "Doe"
    assert res["authors"][0]["given"] == "Jane"
    assert int(res["issued_year"]) == 2020
    assert str(res["volume"]) == "12"
    assert str(res["issue"]) == "3"
    assert res["page"] == "45-57"
    assert res["doi"].lower() == DOI_1
    assert res["type"] == "journal-article"


def test_cr_404_is_none():
    rec = Recorder(lambda req: httpx.Response(404, json={"status": "error"}))
    assert _cr(httpx.MockTransport(rec)).lookup_doi(DOI_1) is None


def test_cr_retries_5xx_then_succeeds(clock):
    answers = iter([httpx.Response(500), httpx.Response(200, json=_cr_message(DOI_1))])
    rec = Recorder(lambda req: next(answers))
    res = _cr(httpx.MockTransport(rec)).lookup_doi(DOI_1)
    assert res is not None
    assert len(rec.requests) == 2
    assert sum(clock.sleeps) > 0


def test_cr_gives_up_after_max_retries():
    rec = Recorder(lambda req: httpx.Response(502))
    with pytest.raises(LookupFailed, match="HTTP 502"):
        _cr(httpx.MockTransport(rec), max_retries=2).lookup_doi(DOI_1)
    assert len(rec.requests) == 3


def test_cr_min_interval_between_requests(clock):
    rec = Recorder(_cr_responder({DOI_1, DOI_2}))

    def timed(req):
        rec.times.append(clock.now)
        return rec(req)

    client = _cr(httpx.MockTransport(timed), min_interval=0.5)
    client.lookup_doi(DOI_1)
    client.lookup_doi(DOI_2)
    assert len(rec.times) == 2
    assert rec.times[1] - rec.times[0] >= 0.5 - 1e-9


def test_cr_default_user_agent_has_no_email():
    rec = Recorder(_cr_responder({DOI_1}))
    _mod().CrossrefClient(
        transport=httpx.MockTransport(rec), min_interval=0.0, max_retries=0
    ).lookup_doi(DOI_1)
    ua = rec.requests[0].headers["user-agent"]
    assert ua.strip()
    assert "@" not in ua
    assert "mailto" not in ua.lower()


# ---------------------------------------------------------------- lookup_all (9)


def test_lookup_fetches_each_identifier_once(tmp_path):
    cands = _cands([_book(ISBN_A), _book(ISBN_B), _paper(DOI_1)])
    ol_rec = Recorder(_ol_responder({ISBN_A}))
    cr_rec = Recorder(_cr_responder({DOI_1}))
    cache = _cache(tmp_path)
    _lookup(cands, cache, ol_rec, cr_rec)
    assert [_isbn_param(r) for r in ol_rec.requests] == [ISBN_A, ISBN_B]
    assert len(cr_rec.requests) == 1
    assert cache.get("isbn", ISBN_A)["status"] == "hit"
    assert cache.get("isbn", ISBN_B)["status"] == "miss"
    assert cache.get("doi", DOI_1)["status"] == "hit"


def test_lookup_second_run_makes_no_requests(tmp_path):
    cands = _cands([_book(ISBN_A), _book(ISBN_B), _paper(DOI_1)])
    cache = _cache(tmp_path)
    _lookup(cands, cache, Recorder(_ol_responder({ISBN_A})), Recorder(_cr_responder({DOI_1})))
    ol_rec, cr_rec = Recorder(_ol_responder({ISBN_A})), Recorder(_cr_responder({DOI_1}))
    _lookup(cands, cache, ol_rec, cr_rec)
    assert ol_rec.requests == []
    assert cr_rec.requests == []


def test_lookup_refresh_refetches(tmp_path):
    cands = _cands([_book(ISBN_A), _book(ISBN_B), _paper(DOI_1)])
    cache = _cache(tmp_path)
    _lookup(cands, cache, Recorder(_ol_responder({ISBN_A})), Recorder(_cr_responder({DOI_1})))
    ol_rec, cr_rec = Recorder(_ol_responder({ISBN_A})), Recorder(_cr_responder({DOI_1}))
    _lookup(cands, cache, ol_rec, cr_rec, refresh=True)
    assert [_isbn_param(r) for r in ol_rec.requests] == [ISBN_A, ISBN_B]
    assert len(cr_rec.requests) == 1


def test_lookup_alternates_tried_in_order_on_miss(tmp_path):
    cands = _cands([_book(ISBN_B, alternates=[ISBN_C])])
    cache = _cache(tmp_path)
    ol_rec = Recorder(_ol_responder({ISBN_C}))
    _lookup(cands, cache, ol_rec, Recorder(_cr_responder(set())))
    assert [_isbn_param(r) for r in ol_rec.requests] == [ISBN_B, ISBN_C]
    assert cache.get("isbn", ISBN_B)["status"] == "miss"
    assert cache.get("isbn", ISBN_C)["status"] == "hit"
    ol_again = Recorder(_ol_responder({ISBN_C}))
    _lookup(cands, cache, ol_again, Recorder(_cr_responder(set())))
    assert ol_again.requests == []


def test_lookup_primary_hit_skips_alternates(tmp_path):
    cands = _cands([_book(ISBN_A, alternates=[ISBN_C])])
    ol_rec = Recorder(_ol_responder({ISBN_A, ISBN_C}))
    _lookup(cands, _cache(tmp_path), ol_rec, Recorder(_cr_responder(set())))
    assert [_isbn_param(r) for r in ol_rec.requests] == [ISBN_A]


def test_lookup_error_is_not_cached_and_is_retried(tmp_path):
    cands = _cands([_book(ISBN_A)])
    cache = _cache(tmp_path)
    _lookup(cands, cache, Recorder(lambda req: httpx.Response(500)), Recorder(_cr_responder(set())))
    rec = cache.get("isbn", ISBN_A)
    assert rec is None or rec["status"] == "error"
    ol_rec = Recorder(_ol_responder({ISBN_A}))
    _lookup(cands, cache, ol_rec, Recorder(_cr_responder(set())))
    assert [_isbn_param(r) for r in ol_rec.requests] == [ISBN_A]
    assert cache.get("isbn", ISBN_A)["status"] == "hit"


def test_lookup_skips_notes_and_queries_chinese_paper_doi(tmp_path):
    cands = _cands([_note(ISBN_A), _paper(DOI_2, language="zh")])
    ol_rec = Recorder(_ol_responder({ISBN_A}))
    cr_rec = Recorder(_cr_responder(set()))  # Crossref miss for the zh paper
    cache = _cache(tmp_path)
    _lookup(cands, cache, ol_rec, cr_rec)
    assert ol_rec.requests == []
    assert len(cr_rec.requests) == 1
    assert cache.get("doi", DOI_2)["status"] == "miss"


def test_lookup_same_isbn_in_two_documents_one_request(tmp_path):
    cands = _cands([_book(ISBN_A), _book(ISBN_A, kind="manual")])
    ol_rec = Recorder(_ol_responder({ISBN_A}))
    _lookup(cands, _cache(tmp_path), ol_rec, Recorder(_cr_responder(set())))
    assert len(ol_rec.requests) == 1


def test_lookup_limit_caps_fetches(tmp_path):
    cands = _cands([_book(ISBN_A), _book(ISBN_B), _book(ISBN_C)])
    ol_rec = Recorder(_ol_responder({ISBN_A, ISBN_B, ISBN_C}))
    _lookup(cands, _cache(tmp_path), ol_rec, Recorder(_cr_responder(set())), limit=1)
    assert len(ol_rec.requests) == 1


# ---------------------------------------------------------------- script (3)


def _run_script(args, capsys):
    old_argv = sys.argv
    sys.argv = [str(SCRIPT), *args]
    try:
        try:
            runpy.run_path(str(SCRIPT), run_name="__main__")
            code = 0
        except SystemExit as exc:
            code = exc.code if exc.code is not None else 0
    finally:
        sys.argv = old_argv
    return code, capsys.readouterr().out


def _write_candidates(tmp_path, docs):
    p = tmp_path / "candidates.json"
    p.write_text(json.dumps(_cands(docs), ensure_ascii=False), encoding="utf-8")
    return p


def _three_books_and_paper():
    return [_book(ISBN_A), _book(ISBN_B), _book(ISBN_C), _paper(DOI_1)]


def test_script_dry_run_counts_fetches_without_requests(tmp_path, capsys):
    cands = _write_candidates(tmp_path, _three_books_and_paper())
    cache = tmp_path / "cache.sqlite"
    code, out = _run_script(
        ["--candidates", str(cands), "--cache", str(cache), "--dry-run"], capsys
    )
    assert code == 0
    assert "4" in re.findall(r"\d+", out)
    assert _mod().LookupCache(cache).get("isbn", ISBN_A) is None


def test_script_dry_run_respects_cache_and_refresh(tmp_path, capsys):
    cands = _write_candidates(tmp_path, _three_books_and_paper())
    cache = tmp_path / "cache.sqlite"
    _mod().LookupCache(cache).put("isbn", ISBN_A, {"status": "hit", "title": "Synthetic"})
    code, out = _run_script(
        ["--candidates", str(cands), "--cache", str(cache), "--dry-run"], capsys
    )
    assert code == 0
    assert "3" in re.findall(r"\d+", out)
    assert _mod().LookupCache(cache).get("isbn", ISBN_A)["status"] == "hit"
    code, out = _run_script(
        ["--candidates", str(cands), "--cache", str(cache), "--dry-run", "--refresh"], capsys
    )
    assert code == 0
    assert "4" in re.findall(r"\d+", out)


def test_script_dry_run_limit(tmp_path, capsys):
    cands = _write_candidates(tmp_path, _three_books_and_paper())
    cache = tmp_path / "cache.sqlite"
    code, out = _run_script(
        ["--candidates", str(cands), "--cache", str(cache), "--dry-run", "--limit", "2"], capsys
    )
    assert code == 0
    assert "2" in re.findall(r"\d+", out)
