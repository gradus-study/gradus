"""Unit tests for deeptutor.services.rag.book_meta_lookup (mock transport only, no network)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import socket
import time

import httpx
import pytest

from deeptutor.services.rag import book_meta_lookup as ml

A = "9787111000013"
B = "9787111000020"
D = "10.1000/syn.2020.001"


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    sleeps: list[float] = []
    now = [100.0]
    monkeypatch.setattr(time, "sleep", lambda s: (sleeps.append(s), now.__setitem__(0, now[0] + s)))
    monkeypatch.setattr(time, "monotonic", lambda: now[0])

    def blocked(*a, **k):
        raise OSError("network blocked")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    return sleeps


def _ol(handler, **kw):
    kw.setdefault("min_interval", 0.0)
    return ml.OpenLibraryClient(transport=httpx.MockTransport(handler), **kw)


def _cr(handler, **kw):
    kw.setdefault("min_interval", 0.0)
    return ml.CrossrefClient(transport=httpx.MockTransport(handler), **kw)


def test_ol_identifiers_block_and_non_dict_payload():
    def h(req):
        return httpx.Response(200, json={f"ISBN:{A}": {"title": "T", "identifiers": {"isbn_13": [A], "isbn_10": ["x"]}}})

    r = _ol(h).lookup_isbn(A)
    assert r["isbn_13"] == [A] and r["isbn_10"] == ["x"] and r["title"] == "T"
    with pytest.raises(ml.LookupFailed):
        _ol(lambda req: httpx.Response(200, json=[1])).lookup_isbn(A)


def test_ol_other_4xx_raises():
    with pytest.raises(ml.LookupFailed):
        _ol(lambda req: httpx.Response(403)).lookup_isbn(A)


def test_retry_after_header_is_honoured(_offline):
    answers = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, json={})])
    _ol(lambda req: next(answers)).lookup_isbn(A)
    assert 7.0 in _offline


def test_transport_error_is_retried():
    calls = []

    def h(req):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json={})

    assert _ol(h).lookup_isbn(A) is None and len(calls) == 2


def test_cr_year_fallback_and_missing_message():
    msg = {"message": {"DOI": D, "title": ["T"], "published-online": {"date-parts": [[2019]]}}}
    r = _cr(lambda req: httpx.Response(200, json=msg)).lookup_doi(D)
    assert r["issued_year"] == 2019 and r["authors"] == [] and r["container_title"] is None
    with pytest.raises(ml.LookupFailed):
        _cr(lambda req: httpx.Response(200, json={"status": "ok"})).lookup_doi(D)


def test_cache_rejects_bad_status_and_kind(tmp_path):
    c = ml.LookupCache(tmp_path / "c.sqlite")
    with pytest.raises(ValueError):
        c.put("isbn", A, {"status": "maybe"})
    with pytest.raises(ValueError):
        c.get("title", A)


def test_cache_keeps_given_fetched_at(tmp_path):
    c = ml.LookupCache(tmp_path / "sub" / "c.sqlite")
    c.put("doi", D, {"status": "hit", "fetched_at": "2020-01-01T00:00:00+00:00"})
    assert c.get("doi", D.upper())["fetched_at"] == "2020-01-01T00:00:00+00:00"


def _doc(kind="book", **kw):
    return {"source_path": "x", "kind": kind, "isbn_primary": None, "isbn_alternates": [], "doi_primary": None, **kw}


def test_error_on_primary_stops_before_alternates(tmp_path):
    seen = []

    def h(req):
        seen.append(req.url.params["bibkeys"])
        return httpx.Response(500)

    cache = ml.LookupCache(tmp_path / "c.sqlite")
    docs = {"documents": [_doc(isbn_primary=A, isbn_alternates=[{"isbn": B}])]}
    st = ml.lookup_all(docs, cache=cache, ol=_ol(h, max_retries=0), cr=_cr(lambda r: httpx.Response(404)))
    assert seen == [f"ISBN:{A}"] and st["error"] == 1
    assert cache.get("isbn", A)["status"] == "error" and cache.get("isbn", B) is None


def test_plan_counts_alternates_possible_and_cached_miss(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    cache.put("isbn", A, {"status": "miss"})
    docs = {"documents": [
        _doc(isbn_primary=A, isbn_alternates=[{"isbn": B}]),
        _doc(isbn_primary="9787543000179", isbn_alternates=[{"isbn": "9787111000051"}]),
        _doc("paper", doi_primary=D.upper()),
        _doc("book", doi_primary=D),  # DOIs are looked up for papers only
    ]}
    st = ml.plan_lookups(docs, cache)
    assert st["would_fetch"] == 3  # B (after cached miss on A), the other primary, the DOI
    assert st["alternates_possible"] == 1 and st["cached"] == 1


def test_documents_without_identifiers_cost_nothing(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    st = ml.plan_lookups({"documents": [_doc(), _doc("note", isbn_primary=A), "junk"]}, cache)
    assert st["would_fetch"] == 0 and st["documents"] == 2


# ---------------------------------------------------------------- identifier checks and record matching
import json  # noqa: E402
from pathlib import Path  # noqa: E402
import runpy  # noqa: E402
import sys  # noqa: E402
from urllib.parse import unquote  # noqa: E402

C = "9787543000179"


def _lookup(docs, cache, ol, cr, **kw):
    return ml.lookup_all({"documents": docs}, cache=cache, ol=ol, cr=cr, **kw)


def _ok_cr(req):
    return httpx.Response(200, json={"message": {"DOI": D, "title": ["T"]}})


def _ol_ok(req):
    isbn = req.url.params["bibkeys"].split(":")[1]
    return httpx.Response(200, json={f"ISBN:{isbn}": {"title": "T", "isbn_13": [isbn]}})


@pytest.mark.parametrize("bad", ["10.1000/../../members/1", "10.1000/..", "10.1000/a/./b", "10.12/x", "x 10.1000/a",
                                 "10.1000/", "11.1000/abc", "10.1000/a b"])
def test_invalid_doi_never_requested(bad):
    seen = []
    cr = _cr(lambda req: (seen.append(req), httpx.Response(200, json={}))[1])
    with pytest.raises(ml.InvalidIdentifier):
        cr.lookup_doi(bad)
    assert seen == []


def test_doi_request_path_is_exactly_works_encoded():
    seen = []
    _cr(lambda req: (seen.append(req), _ok_cr(req))[1]).lookup_doi("10.1000/a(b)<c>#d?e")
    assert seen[0].url.path.startswith("/works/10.1000/a(b)")
    assert unquote(seen[0].url.path) == "/works/10.1000/a(b)<c>#d?e"
    assert seen[0].url.query == b"" and seen[0].url.host == "api.crossref.org"


def test_lookup_all_reports_invalid_doi_without_request(tmp_path):
    seen = []
    cr = _cr(lambda req: (seen.append(req), _ok_cr(req))[1])
    doc = _doc("paper", doi_primary="10.1000/../../members/1")
    st = _lookup([doc], ml.LookupCache(tmp_path / "c.sqlite"), _ol(_ol_ok), cr)
    assert seen == [] and st["invalid_id"] == 1
    assert st["per_document"][0]["doi"]["status"] == "invalid_id"


def test_invalid_isbn_never_requested_or_keyed():
    seen = []
    ol = _ol(lambda req: (seen.append(req), httpx.Response(200, json={}))[1])
    for bad in ["978-7-111-00001-4", "abc", "9787111000013,ISBN:9787543000179", ""]:
        with pytest.raises(ml.InvalidIdentifier):
            ol.lookup_isbn(bad)
    assert seen == []
    with pytest.raises(ml.InvalidIdentifier):
        ml.normalize_key("isbn", "garbage")


def test_lookup_all_skips_malformed_isbn(tmp_path):
    seen = []
    ol = _ol(lambda req: (seen.append(req), _ol_ok(req))[1])
    doc = _doc(isbn_primary="12345", isbn_alternates=[{"isbn": A}])
    st = _lookup([doc], ml.LookupCache(tmp_path / "c.sqlite"), ol, _cr(_ok_cr))
    assert st["invalid_id"] == 1 and len(seen) == 1 and seen[0].url.params["bibkeys"] == f"ISBN:{A}"


def test_ol_requires_exact_key_and_flags_mismatch():
    other = lambda req: httpx.Response(200, json={f"ISBN:{B}": {"title": "Other", "isbn_13": [B]}})  # noqa: E731
    assert _ol(other).lookup_isbn(A) is None
    wrong = lambda req: httpx.Response(200, json={f"ISBN:{A}": {"title": "X", "isbn_13": [B]}})  # noqa: E731
    r = _ol(wrong).lookup_isbn(A)
    assert r is not None and r["isbn_mismatch"] is True
    assert _ol(_ol_ok).lookup_isbn(A)["isbn_mismatch"] is False
    ten = lambda req: httpx.Response(200, json={f"ISBN:{A}": {"title": "X", "isbn_10": ["7-111-00000-X"]}})  # noqa: E731
    assert _ol(ten).lookup_isbn(A)["isbn_mismatch"] is True


def test_ol_isbn10_form_counts_as_match():
    ten = lambda req: httpx.Response(200, json={"ISBN:9787111000051": {"title": "X", "isbn_10": ["7111000056"]}})  # noqa: E731
    assert _ol(ten).lookup_isbn("7-111-00005-6")["isbn_mismatch"] is False


def test_refresh_error_keeps_prior_record(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    _lookup([_doc(isbn_primary=A)], cache, _ol(_ol_ok), _cr(_ok_cr))
    before = cache.get("isbn", A)
    st = _lookup([_doc(isbn_primary=A)], cache, _ol(lambda r: httpx.Response(500), max_retries=0), _cr(_ok_cr), refresh=True)
    after = cache.get("isbn", A)
    assert after["status"] == "hit" and after["title"] == "T" and after["fetched_at"] == before["fetched_at"]
    assert "last_error" in after and "last_error_at" in after
    assert st["kept_on_error"] == 1 and st["per_document"][0]["isbn"]["resolved"] == A


def test_breaker_opens_after_four_failures(tmp_path):
    seen = []
    ol = _ol(lambda req: (seen.append(1), httpx.Response(503))[1], max_retries=0)
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    docs = [_doc(isbn_primary=x) for x in [A, B, C, "9787111000051", "9791002000303", "9783001002006"]]
    st = _lookup(docs, cache, ol, _cr(_ok_cr))
    assert len(seen) == 4 and st["error"] == 4 and st["skipped_breaker"] == 2
    assert st["breaker_open"] == ["openlibrary"]
    assert cache.get("isbn", "9783001002006") is None  # skipped ones are not cached


def test_retry_after_over_cap_trips_breaker_without_sleeping(_offline):
    ol = _ol(lambda req: httpx.Response(429, headers={"retry-after": "3600"}))
    with pytest.raises(ml.LookupFailed):
        ol.lookup_isbn(A)
    assert ol.breaker_open and max(_offline, default=0) < 60
    with pytest.raises(ml.BreakerOpen):
        ol.lookup_isbn(B)


def test_retry_after_http_date_parsed(_offline, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    fixed_now = datetime(2025, 1, 1, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is not None else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(ml, "datetime", FrozenDateTime)
    when = format_datetime(fixed_now + timedelta(seconds=20), usegmt=True)
    answers = iter([httpx.Response(429, headers={"retry-after": when}), httpx.Response(200, json={})])
    _ol(lambda req: next(answers)).lookup_isbn(A)
    assert any(10 <= s <= 21 for s in _offline)
    far = format_datetime(fixed_now + timedelta(hours=2), usegmt=True)
    ol = _ol(lambda req: httpx.Response(429, headers={"retry-after": far}))
    with pytest.raises(ml.LookupFailed):
        ol.lookup_isbn(A)
    assert ol.breaker_open


def test_success_resets_failure_count():
    seq = iter([503, 200, 503, 503, 503, 200])
    ol = _ol(lambda req: httpx.Response(next(seq), json={}), max_retries=0)
    for _ in range(3):
        try:
            ol.lookup_isbn(A)
        except ml.LookupFailed:
            pass
    assert not ol.breaker_open


def test_cache_is_versioned_wal_and_closable(tmp_path):
    import sqlite3

    path = tmp_path / "c.sqlite"
    with ml.LookupCache(path) as c:
        c.put("isbn", A, {"status": "hit"})
    db = sqlite3.connect(path)
    assert db.execute("select value from meta where key='schema_version'").fetchone()[0] == "1"
    assert db.execute("pragma journal_mode").fetchone()[0].lower() == "wal"
    db.close()


def test_cache_corrupt_or_wrong_schema_raises_cache_error(tmp_path):
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"this is not a sqlite file" * 50)
    with pytest.raises(ml.CacheError):
        ml.LookupCache(bad)
    import sqlite3

    odd = tmp_path / "odd.sqlite"
    db = sqlite3.connect(odd)
    db.execute("create table meta (key text primary key, value text not null)")
    db.execute("insert into meta values ('schema_version', '99')")
    db.commit()
    db.close()
    with pytest.raises(ml.CacheError):
        ml.LookupCache(odd)


def test_cache_usable_from_another_thread(tmp_path):
    import threading

    c = ml.LookupCache(tmp_path / "c.sqlite")
    out = []
    t = threading.Thread(target=lambda: (c.put("doi", D, {"status": "miss"}), out.append(c.get("doi", D))))
    t.start()
    t.join()
    assert out[0]["status"] == "miss"


def test_path_service_lookup_db(tmp_path):
    from deeptutor.services.path_service import PathService

    assert PathService(workspace_root=tmp_path).get_book_meta_lookup_db() == tmp_path.resolve() / "book_meta_lookup.sqlite"


def test_clients_close_http():
    ol = _ol(_ol_ok)
    with ol:
        pass
    assert ol._http.is_closed


def _script(args, capsys):
    script = Path(__file__).resolve().parents[3] / "scripts" / "book_meta_lookup.py"
    old = sys.argv
    sys.argv = [str(script), *args]
    try:
        try:
            runpy.run_path(str(script), run_name="__main__")
            code = 0
        except SystemExit as exc:
            code = exc.code or 0
    finally:
        sys.argv = old
    return code, capsys.readouterr()


def test_script_cache_error_exit_2_and_limit_validation(tmp_path, capsys):
    cand = tmp_path / "c.json"
    cand.write_text(json.dumps({"documents": []}))
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"garbage" * 100)
    code, _ = _script(["--candidates", str(cand), "--cache", str(bad), "--dry-run"], capsys)
    assert code == 2
    code, _ = _script(["--candidates", str(cand), "--cache", str(tmp_path / "ok.sqlite"), "--limit", "0", "--dry-run"], capsys)
    assert code == 2  # argparse error


def test_script_out_file_and_dry_run_unique_alternates(tmp_path, capsys):
    docs = [_doc(isbn_primary=A, isbn_alternates=[{"isbn": C}]), _doc(isbn_primary=B, isbn_alternates=[{"isbn": C}])]
    cand = tmp_path / "c.json"
    cand.write_text(json.dumps({"documents": docs}))
    out = tmp_path / "o.json"
    code, cap = _script(["--candidates", str(cand), "--cache", str(tmp_path / "k.sqlite"), "--dry-run", "--out", str(out)], capsys)
    assert code == 0 and "would fetch 2" in cap.out and "alternates possible after primary misses: 1" in cap.out
    data = json.loads(out.read_text())
    assert data["stats"]["would_fetch"] == 2 and len(data["per_document"]) == 2


def test_ol_lossless_view():
    rec = {"title": "T", "key": "/books/OL1M", "by_statement": "by X", "publish_places": [{"name": "Beijing"}],
           "isbn_13": [A], "weird": {"keep": 1}}
    r = _ol(lambda req: httpx.Response(200, json={f"ISBN:{A}": rec})).lookup_isbn(A)
    assert r["raw"] == rec and r["source"] == "openlibrary" and r["query_key"] == A
    assert r["key"] == "/books/OL1M" and r["by_statement"] == "by X" and r["publish_places"] == ["Beijing"]


def test_crossref_lossless_view_and_odd_dates():
    msg = {"DOI": D, "title": ["T"], "subtitle": ["S"], "short-container-title": ["J"], "ISSN": ["1234-5678"],
           "ISBN": ["x"], "language": "en", "article-number": "e12", "reference": [{"k": 1}],
           "author": [{"family": "Doe", "given": "J"}, {"name": "Consortium X"}],
           "editor": [{"family": "Ed", "given": "E"}], "issued": {"date-parts": [["n.d."]]},
           "published-print": {"date-parts": [[2021, 3]]}}
    r = _cr(lambda req: httpx.Response(200, json={"message": msg})).lookup_doi(D)
    assert r["authors"] == [{"family": "Doe", "given": "J"}, {"name": "Consortium X", "org": True}]
    assert r["issued_year"] == 2021 and r["issued_date_parts"] == [["n.d."]]
    assert r["subtitle"] == "S" and r["short_container_title"] == "J" and r["issn"] == ["1234-5678"]
    assert r["language"] == "en" and r["article_number"] == "e12" and r["editor"][0]["family"] == "Ed"
    assert "reference" not in r["raw"] and r["raw"]["DOI"] == D and r["source"] == "crossref"
    for odd in ([], [[]], "x", None, [[None]], [[True]], [["2020"]]):
        m = {"DOI": D, "issued": {"date-parts": odd}}
        rr = _cr(lambda req, m=m: httpx.Response(200, json={"message": m})).lookup_doi(D)
        assert rr["issued_year"] in (None, 2020)


def test_cache_record_keeps_raw_and_source(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    _lookup([_doc(isbn_primary=A)], cache, _ol(_ol_ok), _cr(_ok_cr))
    rec = cache.get("isbn", A)
    assert rec["raw"]["title"] == "T" and rec["source"] == "openlibrary" and rec["query_key"] == A


def test_public_single_document_resolvers(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    ol = _ol(lambda req: httpx.Response(200, json={}) if req.url.params["bibkeys"].endswith(A) else _ol_ok(req))
    info = ml.resolve_isbn_chain(_doc(isbn_primary=A, isbn_alternates=[{"isbn": B}]), cache, ol)
    assert info["resolved"] == B and [c["status"] for c in info["chain"]] == ["miss", "hit"]
    d = ml.resolve_doi(_doc("paper", doi_primary=D.upper()), cache, _cr(_ok_cr))
    assert d == {"doi": D, "status": "hit"}
    assert ml.resolve_doi(_doc("book", doi_primary=D), cache, _cr(_ok_cr))["status"] is None


def test_permanent_4xx_cached_as_invalid_not_retried(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    st = _lookup([_doc(isbn_primary=A)], cache, _ol(lambda r: httpx.Response(400)), _cr(_ok_cr))
    assert st["invalid"] == 1 and st["error"] == 0
    rec = cache.get("isbn", A)
    assert rec["status"] == "invalid" and rec["http_status"] == 400
    seen = []
    _lookup([_doc(isbn_primary=A)], cache, _ol(lambda r: (seen.append(1), httpx.Response(200, json={}))[1]), _cr(_ok_cr))
    assert seen == []


def test_invalid_status_continues_to_alternates(tmp_path):
    def h(req):
        return httpx.Response(400) if req.url.params["bibkeys"].endswith(A) else _ol_ok(req)

    st = _lookup([_doc(isbn_primary=A, isbn_alternates=[{"isbn": B}])], ml.LookupCache(tmp_path / "c.sqlite"), _ol(h), _cr(_ok_cr))
    assert st["per_document"][0]["isbn"]["resolved"] == B


def test_redirects_not_followed():
    seen = []

    def h(req):
        seen.append(req.url.host)
        return httpx.Response(302, headers={"location": "https://evil.example/x"})

    with pytest.raises(ml.LookupFailed):
        _ol(h).lookup_isbn(A)
    assert seen == ["openlibrary.org"]


# ---------------------------------------------------------------- refresh, malformed bodies, cache errors


def test_non_ascii_digit_isbn_rejected():
    arabic = "".join(chr(0x0660 + int(c)) for c in A)  # Arabic-Indic digits, same checksum
    assert ml.canonical_isbn(arabic) is None
    with pytest.raises(ml.InvalidIdentifier):
        ml.normalize_key("isbn", arabic)
    assert ml.canonical_isbn("978-7-111-00001-3") == A
    chain, bad = ml._plan_isbns({"kind": "book", "isbn_primary": arabic, "isbn_alternates": []})
    assert chain == [] and bad == 1


def test_refresh_miss_keeps_prior_hit(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    _lookup([_doc(isbn_primary=A)], cache, _ol(_ol_ok), _cr(_ok_cr))
    for answer in (httpx.Response(200, json={}), httpx.Response(404)):
        st = _lookup([_doc(isbn_primary=A)], cache, _ol(lambda r, a=answer: a), _cr(_ok_cr), refresh=True)
        rec = cache.get("isbn", A)
        assert rec["status"] == "hit" and rec["title"] == "T" and "last_refresh_miss_at" in rec
        assert st["kept_on_refresh_miss"] == 1 and st["miss"] == 0
        assert st["per_document"][0]["isbn"]["resolved"] == A


def test_non_refresh_miss_and_refresh_of_miss_unchanged(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    st = _lookup([_doc(isbn_primary=A)], cache, _ol(lambda r: httpx.Response(200, json={})), _cr(_ok_cr))
    assert st["miss"] == 1 and cache.get("isbn", A)["status"] == "miss"
    st = _lookup([_doc(isbn_primary=A)], cache, _ol(_ol_ok), _cr(_ok_cr), refresh=True)
    assert cache.get("isbn", A)["status"] == "hit" and st["kept_on_refresh_miss"] == 0


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]", b'"str"', b"42"])
def test_malformed_200_body_is_failure_not_miss(body):
    with pytest.raises(ml.LookupFailed):
        _ol(lambda r: httpx.Response(200, content=body)).lookup_isbn(A)
    with pytest.raises(ml.LookupFailed):
        _cr(lambda r: httpx.Response(200, content=body)).lookup_doi(D)


def test_malformed_crossref_message_and_ol_record():
    for m in ({"message": "x"}, {"message": [1]}, {"message": None}, {}):
        with pytest.raises(ml.LookupFailed):
            _cr(lambda r, m=m: httpx.Response(200, json=m)).lookup_doi(D)
    with pytest.raises(ml.LookupFailed):
        _ol(lambda r: httpx.Response(200, json={f"ISBN:{A}": "oops"})).lookup_isbn(A)


def test_malformed_body_is_cached_as_error_not_miss(tmp_path):
    cache = ml.LookupCache(tmp_path / "c.sqlite")
    st = _lookup([_doc(isbn_primary=A)], cache, _ol(lambda r: httpx.Response(200, content=b"[]")), _cr(_ok_cr))
    assert st["error"] == 1 and st["miss"] == 0 and cache.get("isbn", A)["status"] == "error"


def test_cache_errors_wrapped_and_connection_closed(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "c.sqlite"
    c = ml.LookupCache(path)
    c.put("isbn", A, {"status": "hit"})
    c._db.execute("UPDATE lookup SET record = 'not json'")
    c._db.commit()
    with pytest.raises(ml.CacheError):
        c.get("isbn", A)
    c._db.close()
    with pytest.raises(ml.CacheError):
        c.get("isbn", B)  # sqlite3.ProgrammingError on a closed connection
    with pytest.raises(ml.CacheError):
        c.put("isbn", B, {"status": "hit"})
    # a failed init closes its connection
    closed = []
    real = sqlite3.connect

    class Spy:
        def __init__(self, inner):
            self.inner = inner

        def execute(self, *a, **k):
            return self.inner.execute(*a, **k)

        def commit(self):
            return self.inner.commit()

        def close(self):
            closed.append(1)
            self.inner.close()

    db = sqlite3.connect(tmp_path / "odd.sqlite")
    db.execute("create table meta (key text primary key, value text not null)")
    db.execute("insert into meta values ('schema_version', '99')")
    db.commit()
    db.close()
    monkeypatch.setattr(ml.sqlite3, "connect", lambda *a, **k: Spy(real(*a, **k)))
    with pytest.raises(ml.CacheError):
        ml.LookupCache(tmp_path / "odd.sqlite")
    assert closed == [1]


def test_script_mid_run_cache_error_exit_2(tmp_path, capsys, monkeypatch):
    cand = tmp_path / "c.json"
    cand.write_text(json.dumps({"documents": [_doc(isbn_primary=A)]}))
    cache_path = tmp_path / "k.sqlite"
    ml.LookupCache(cache_path).put("isbn", A, {"status": "hit"})
    import sqlite3

    db = sqlite3.connect(cache_path)
    db.execute("UPDATE lookup SET record = 'garbage'")
    db.commit()
    db.close()
    code, cap = _script(["--candidates", str(cand), "--cache", str(cache_path), "--dry-run"], capsys)
    assert code == 2 and "cannot read lookup cache" in cap.err


def test_clients_ignore_proxy_environment(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    ol = ml.OpenLibraryClient()
    cr = ml.CrossrefClient()
    try:
        assert ol._http.trust_env is False and cr._http.trust_env is False
        assert not ol._http._mounts and not cr._http._mounts
    finally:
        ol.close()
        cr.close()
