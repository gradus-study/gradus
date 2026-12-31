"""Bib write-back after incremental ingest.


Offline only: Open Library and Crossref are reached through httpx.MockTransport. An autouse
guard fails any test that opens a real socket. The bib clock is a SimClock; time.monotonic and
time.sleep are replaced with a fake clock for the rate limiter. No LLM. No book text: every
string is SYNTH.

Fixed public surface:

  deeptutor/services/ocr_incremental/bib.py
    STATUS_PENDING == "pending"; STATUS_FINAL == "final"; MAX_ATTEMPTS == 5;
    BACKOFF_S == (60, 300, 1800, 7200, 43200)
    BibSettings.from_dict(d) -> BibSettings (fields enabled, lookup_cache, max_attempts, backoff_s)
    BibLookup(cache, ol, cr)
    PendingBibIndex(path): entries() -> list[dict] (reloads), add(entry), remove(raw_name)
    write_bib(job, *, lookup, clock, allow_network, index=None, settings=None) -> str
    retry_pending(index, *, lookup, clock, settings=None) -> list[str]
    make_write_bib_step(lookup, *, clock, index=None, settings=None) -> Callable[[IngestJob], None]
  deeptutor/services/ocr_incremental/ingest.py
    StepSet gains an optional field write_bib (default None), run after write_manifest;
    STEP_ORDER is unchanged; a failure inside write_bib never fails ingest_document.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
import contextlib
import dataclasses
import importlib
import json
from pathlib import Path
import socket
import sys
import threading
import time
from urllib.parse import unquote
import uuid

import httpx
import pytest

from tests._support.network import offline_network_guard

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BIB = "deeptutor.services.ocr_incremental.bib"
INGEST = "deeptutor.services.ocr_incremental.ingest"
CLOCK = "tests._support.clock"
LOOKUP = "deeptutor.services.rag.book_meta_lookup"
PUBLISH = "deeptutor.services.rag.book_meta_publish"

# Synthetic identifiers. ISBN-13 check digits verified. No real books.
ISBN_A = "9787111000013"
ISBN_B = "9787111000020"
ISBN_C = "9787543000179"
ISBN_D = "9787111000051"
ISBN_E = "9787111000075"
DOI_1 = "10.1000/syn.2020.001"
T0 = 1_700_000_000.0
SECRET = "SYNTHTOKEN-QZ"

# Synthetic CIP block in the stage A fixture style (invented title, author, publisher).
CIP_TEXT = (
    "图书在版编目（CIP）数据\n"
    "合成教材 / 白云鹤编著. —2版. —北京：合成出版社，2019.5\n"
    "ISBN 978-7-111-00001-3\n"
    "CIP数据核字(2019)第000001号"
)

# Fixed review strings of book_meta_merge, plus lookup_unavailable.
ALLOWED_REVIEW = frozenset(
    {
        "no_bibliographic_source",
        "book_doi_only",
        "isbn_mismatch",
        "volume_conflict",
        "ol_low_score",
        "cr_low_score",
        "title_disagreement",
        "volume_unverified",
        "isbn_tie",
        "isbn_ambiguous_volume",
        "isbn_no_anchor",
        "cip_unparsed",
        "cip_edition_conflict",
        "doi_uncertain",
        "lookup_unavailable",
    }
)


# ----------------------------------------------------------------- fixtures and helpers


def _need(name: str):
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        pytest.fail(f"not implemented yet: {name} ({exc.name})")


def _bib():
    return _need(BIB)


def _ingest():
    return _need(INGEST)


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
def fake_time(monkeypatch):
    clk = FakeClock()
    monkeypatch.setattr(time, "monotonic", clk.monotonic)
    monkeypatch.setattr(time, "sleep", clk.sleep)
    return clk


@pytest.fixture(autouse=True)
def _inline_pdf_backend(monkeypatch):
    """Run PDF calls in-process: the fake clock freezes ``time.monotonic``, which the worker
    pool's pipe waits rely on."""
    from deeptutor.utils import pdf_backend
    from deeptutor.utils.pdf_backend import _worker

    def call(operation, *args, timeout):
        return _worker.execute(operation, *args)

    monkeypatch.setattr(pdf_backend, "call", call)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    with offline_network_guard(monkeypatch, message="network blocked by this test") as attempts:
        yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


@pytest.fixture
def sim():
    clock_mod = _need(CLOCK)
    return clock_mod.SimClock(T0)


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


def _cr_message(doi):
    return {
        "DOI": doi,
        "title": ["Synthetic Paper Title"],
        "container-title": ["Synthetic Journal"],
        "issued": {"date-parts": [[2020]]},
        "author": [{"family": "Synthetic", "given": "Ada"}],
        "volume": "3",
        "page": "1-9",
        "type": "journal-article",
    }


class Net:
    """Mock Open Library and Crossref. Modes: 'hit' (known ids answer), 'miss', 'down' (ConnectError)."""

    def __init__(self, *, ol="hit", cr="hit", known_isbns=(), known_dois=()):
        self.ol_mode = ol
        self.cr_mode = cr
        self.known_isbns = set(known_isbns)
        self.known_dois = set(known_dois)
        self.requests: list[tuple[str, httpx.Request]] = []

    def ol_transport(self):
        return httpx.MockTransport(self._handle_ol)

    def cr_transport(self):
        return httpx.MockTransport(self._handle_cr)

    def _handle_ol(self, req):
        self.requests.append(("ol", req))
        if self.ol_mode == "down":
            raise httpx.ConnectError("synthetic outage", request=req)
        isbn = req.url.params["bibkeys"].split(":", 1)[1]
        if self.ol_mode == "hit" and isbn in self.known_isbns:
            return httpx.Response(200, json=_ol_payload(isbn))
        return httpx.Response(200, json={})

    def _handle_cr(self, req):
        self.requests.append(("cr", req))
        if self.cr_mode == "down":
            raise httpx.ConnectError("synthetic outage", request=req)
        doi = unquote(req.url.path).split("/works/", 1)[1]
        if self.cr_mode == "hit" and doi.lower() in self.known_dois:
            return httpx.Response(200, json={"status": "ok", "message": _cr_message(doi)})
        return httpx.Response(404, json={})

    def ol_requests(self):
        return [r for s, r in self.requests if s == "ol"]

    def cr_requests(self):
        return [r for s, r in self.requests if s == "cr"]


def _lookup(scratch: Path, net: Net | None = None):
    """BibLookup with the real persistent LookupCache at scratch/lookup.sqlite (local file only)."""
    lk = _need(LOOKUP)
    bib = _bib()
    cache = lk.LookupCache(scratch / "lookup.sqlite")
    ol = cr = None
    if net is not None:
        ol = lk.OpenLibraryClient(net.ol_transport(), max_retries=0)
        cr = lk.CrossrefClient(net.cr_transport(), max_retries=0)
    return bib.BibLookup(cache=cache, ol=ol, cr=cr)


def _index(scratch: Path):
    return _bib().PendingBibIndex(scratch / "bib_pending.json")


def _ocr_file(path: Path, texts, ocr_titles=()) -> Path:
    pages = []
    for i, t in enumerate(texts):
        elements = [{"category": "text", "content": t, "bbox": [0, 0, 500, 500]}]
        if i == 0:
            elements = [
                {"category": "doc_title", "content": title, "bbox": [0, 0, 500, 50]}
                for title in ocr_titles
            ] + elements
        pages.append({"page_index": i, "source": "ocr", "engine": "ovisocr3", "elements": elements})
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": "ocr_pages",
        "version": 2,
        "engine": "ovisocr",
        "engine_version": "ovisocr3",
        "pages": pages,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def _job(
    base: Path,
    kb_id: str,
    raw_name: str,
    *,
    texts=("SYNTH plain page.",),
    source_kind="textbook",
    tags=(),
    sha=None,
    replaces=None,
    replaces_sha256=None,
    kb_key=None,
    ocr_titles=(),
):
    """IngestJob with a placeholder raw file and a synthetic v2 OCR document (no real PDF)."""
    ingest = _ingest()
    from deeptutor.access.account import get_current_user

    base = Path(base)
    raw = base / kb_id / "raw" / raw_name
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(b"SYNTH")
    metadata = raw.parent.parent / "metadata.json"
    if not metadata.exists():
        metadata.write_text(
            json.dumps({"library_search_label": f"synthetic-{kb_id}"}), encoding="utf-8"
        )
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(metadata, raw_name)
    seed = f"{kb_id}:{raw_name}:{texts}:{ocr_titles}"
    ocr = _ocr_file(
        base / "_ocr" / f"{uuid.uuid5(uuid.NAMESPACE_URL, seed)}.json", texts, ocr_titles
    )
    return ingest.IngestJob(
        owner=get_current_user().id,
        kb_id=kb_id,
        kb_base=base,
        raw_name=raw_name,
        sha256=sha or (uuid.uuid5(uuid.NAMESPACE_URL, seed + ":sha").hex * 2),
        source_pdf=base / "_missing.pdf",  # unreadable PDF: no text layer, no PDF metadata
        ocr_pages_path=ocr,
        tags=list(tags),
        discipline="synthetic",
        source_kind=source_kind,
        upload_refs=[{
            "file_id": uuid.uuid5(uuid.NAMESPACE_URL, seed + ":file").hex,
            "filename": raw_name,
        }],
        replaces=replaces,
        replaces_sha256=replaces_sha256,
        kb_key=kb_key,
    )


def _entry_for(job):
    """The real write_doc_meta: creates the doc_meta entry (bib is written only after this)."""
    _ingest().write_doc_meta(job)


def _meta(job) -> dict:
    return json.loads((job.kb_dir / "doc_meta.json").read_text(encoding="utf-8"))


def _entry(job) -> dict:
    from deeptutor.knowledge.document_registry import document_id_for_path

    document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
    return _meta(job)[document_id]


def _bib_of(job):
    return _entry(job).get("bib")


def _set_bib(job, bib):
    data = _meta(job)
    from deeptutor.knowledge.document_registry import document_id_for_path

    document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
    data[document_id]["bib"] = bib
    (job.kb_dir / "doc_meta.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _offline(job, lookup, clock, index=None):
    return _bib().write_bib(job, lookup=lookup, clock=clock, allow_network=False, index=index)


def _retry(index, lookup, clock):
    return _bib().retry_pending(index, lookup=lookup, clock=clock)


def _noop(job):
    return None


# ----------------------------------------------------------------- surface and settings


def test_public_surface_and_stepset_field():
    bib = _bib()
    assert bib.STATUS_PENDING == "pending"
    assert bib.STATUS_FINAL == "final"
    assert bib.MAX_ATTEMPTS == 5
    assert tuple(bib.BACKOFF_S) == (60, 300, 1800, 7200, 43200)
    for name in (
        "BibLookup",
        "BibSettings",
        "PendingBibIndex",
        "write_bib",
        "retry_pending",
        "make_write_bib_step",
    ):
        assert hasattr(bib, name), f"missing {name}"
    ingest = _ingest()
    fields = {f.name: f for f in dataclasses.fields(ingest.StepSet)}
    assert "write_bib" in fields and fields["write_bib"].default is None
    assert ingest.STEP_ORDER == (
        "import_cache",
        "assemble",
        "add_documents",
        "write_doc_meta",
        "write_manifest",
    )


def test_settings_defaults_and_bounds(tmp_path):
    bib = _bib()
    s = bib.BibSettings.from_dict({})
    assert s.enabled is True
    assert s.max_attempts == 5
    assert tuple(s.backoff_s) == (60, 300, 1800, 7200, 43200)
    assert s.lookup_cache is None
    assert bib.BibSettings.from_dict({"enabled": False}).enabled is False
    p = tmp_path / "shared.sqlite"
    assert Path(bib.BibSettings.from_dict({"lookup_cache": str(p)}).lookup_cache) == p
    for bad in ({"max_attempts": 0}, {"max_attempts": 11}):
        with pytest.raises(ValueError):
            bib.BibSettings.from_dict(bad)


def test_module_has_no_llm_or_raw_socket_imports():
    bib = _bib()
    tree = ast.parse(Path(bib.__file__).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    banned = {"openai", "anthropic", "litellm", "langchain", "requests", "socket", "urllib"}
    bad = sorted(
        n for n in names if n.split(".")[0] in banned or n.startswith("deeptutor.services.llm")
    )
    assert bad == [], f"forbidden imports: {bad}"


# ----------------------------------------------------------------- ingest-time (offline)


def test_ingest_writes_offline_merge_and_pends_only_the_upgrade(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    assert _offline(job, lookup, sim, index=index) == "pending"
    assert net.requests == [], "ingest-time write must not touch the network"
    bib = _bib_of(job)
    # Offline merge result is written at once: no CIP, no OCR title -> cleaned filename.
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["sources"]["title"] == "filename"
    assert bib["status"] == "pending"
    assert bib["attempts"] == 0
    assert bib["next_attempt_at"] == T0
    assert [e["raw_name"] for e in index.entries()] == [job.raw_name]


def test_note_skips_all_lookups(tmp_path, sim):
    net = Net(ol="hit", cr="hit", known_isbns=(ISBN_A,), known_dois=(DOI_1,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin",
        "kbA",
        "SYNTH Notes Delta.pdf",
        texts=[f"ISBN {ISBN_A} DOI: {DOI_1}"],
        source_kind="note",
    )
    _entry_for(job)
    assert (
        _bib().write_bib(job, lookup=lookup, clock=sim, allow_network=True, index=index)
        == "skipped_note"
    )
    assert _retry(index, lookup, sim) == []
    assert net.requests == []
    bib = _bib_of(job)
    assert bib["status"] == "final"
    assert bib["display_label"].endswith("（笔记）")
    assert "next_attempt_at" not in bib
    assert index.entries() == []


# ----------------------------------------------------------------- lookups and merge


def test_retry_upgrades_book_from_open_library(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    assert _offline(job, lookup, sim, index=index) == "pending"
    assert _retry(index, lookup, sim) == ["final"]
    assert len(net.ol_requests()) == 1
    bib = _bib_of(job)
    assert bib["status"] == "final"
    assert bib["isbn"] == ISBN_A
    assert bib["sources"]["title"] == "openlibrary"
    assert "Synthetic Title Alpha" in bib["display_label"]
    assert "attempts" not in bib and "next_attempt_at" not in bib and "last_error" not in bib
    assert isinstance(bib["review"], list) and all(isinstance(x, str) for x in bib["review"])
    assert index.entries() == [], "a final entry leaves the pending index"


def test_filename_fallback_without_any_source(tmp_path, sim):
    net = Net()
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin",
        "kbA",
        "SYNTHFallback Primer (books.example-library.test).pdf",
        texts=["SYNTH plain page with no identifiers."],
    )
    _entry_for(job)
    assert (
        _bib().write_bib(job, lookup=lookup, clock=sim, allow_network=True, index=index) == "final"
    )
    assert net.requests == []
    bib = _bib_of(job)
    assert bib["status"] == "final"
    assert "SYNTHFallback Primer" in bib["display_label"]
    assert "example-library" not in bib["display_label"]
    assert "no_bibliographic_source" in bib["review"]
    assert bib["sources"]["title"] == "filename"
    assert index.entries() == []


def test_ingest_completes_with_pending_bib_and_no_network(tmp_path, sim):
    ingest = _ingest()
    net = Net(ol="down")
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin",
        "kbA",
        "Synthetic Title Alpha.pdf",
        texts=[f"ISBN {ISBN_A}"],
        tags=["教材"],
    )
    steps = ingest.StepSet(
        import_cache=_noop,
        assemble=_noop,
        add_documents=_noop,
        write_doc_meta=ingest.write_doc_meta,
        write_manifest=_noop,
        write_bib=_bib().make_write_bib_step(lookup, clock=sim, index=index),
    )
    ingest.ingest_document(job, steps)  # must not raise
    assert job.raw_path.is_file()
    entry = _entry(job)
    assert entry["tags"] == ["教材"]
    assert entry["bib"]["status"] == "pending"
    assert entry["bib"]["title"] == "Synthetic Title Alpha"
    assert net.requests == []


# ----------------------------------------------------------------- network failure and retry


def test_network_failure_keeps_pending_with_one_attempt(tmp_path, sim):
    net = Net(ol="down", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    _offline(job, lookup, sim, index=index)
    assert _retry(index, lookup, sim) == ["pending"]  # must not raise
    bib = _bib_of(job)
    assert bib["status"] == "pending"
    assert bib["attempts"] == 1
    assert bib["last_error"] == "network_error"
    assert bib["next_attempt_at"] == T0 + 60
    assert net.ol_requests(), "the retry pass is the only place where the lookup is attempted"


def test_backoff_skips_requests_until_due(tmp_path, sim):
    net = Net(ol="down", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    _offline(job, lookup, sim, index=index)
    assert _retry(index, lookup, sim) == ["pending"]
    before = len(net.requests)
    sim.set(T0 + 10)
    assert _retry(index, lookup, sim) == ["not_due"]
    assert len(net.requests) == before
    sim.set(T0 + 60)
    assert _retry(index, lookup, sim) == ["pending"]
    bib = _bib_of(job)
    assert bib["attempts"] == 2
    assert bib["next_attempt_at"] == T0 + 60 + 300


def test_attempts_are_bounded(tmp_path, sim):
    net = Net(ol="down", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    _offline(job, lookup, sim, index=index)
    for _ in range(5):
        sim.set(_bib_of(job)["next_attempt_at"])
        assert _retry(index, lookup, sim) in (["pending"], ["final"])
    bib = _bib_of(job)
    assert bib["status"] == "final"
    assert "lookup_unavailable" in bib["review"]
    assert "next_attempt_at" not in bib
    assert bib["title"] == "Synthetic Title Alpha", "the offline bib stays after exhaustion"
    assert index.entries() == [], "an exhausted entry leaves the pending index"
    count = len(net.requests)
    sim.set(T0 + 10**7)
    assert _retry(index, lookup, sim) == []
    assert len(net.requests) == count


def test_later_retry_fills_after_outage(tmp_path, sim):
    net = Net(ol="down", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    _offline(job, lookup, sim, index=index)
    assert _retry(index, lookup, sim) == ["pending"]
    net.ol_mode = "hit"
    sim.set(_bib_of(job)["next_attempt_at"])
    assert _retry(index, lookup, sim) == ["final"]
    bib = _bib_of(job)
    assert bib["sources"]["title"] == "openlibrary"
    for key in ("attempts", "next_attempt_at", "last_error"):
        assert key not in bib, key


def test_breaker_open_never_raises_and_sends_nothing(tmp_path, sim):
    net = Net(ol="down")
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    isbns = [ISBN_A, ISBN_B, ISBN_C, ISBN_D, ISBN_E]
    jobs = []
    for i, isbn in enumerate(isbns):
        job = _job(
            tmp_path / "data" / "admin", "kbA", f"Synthetic Book {i}.pdf", texts=[f"ISBN {isbn}"]
        )
        _entry_for(job)
        _offline(job, lookup, sim, index=index)
        jobs.append(job)
    outcomes = _retry(index, lookup, sim)  # must not raise
    assert outcomes == ["pending"] * 5
    assert len(net.ol_requests()) == 4, "breaker opens after 4 consecutive failures"
    assert _bib_of(jobs[4])["last_error"] == "breaker_open"


def test_only_identifiers_leave_the_machine(tmp_path, sim):
    net = Net(ol="hit", cr="hit", known_isbns=(ISBN_A,), known_dois=(DOI_1,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    book = _job(
        tmp_path / "data" / "admin",
        "kbA",
        f"Synthetic Title Alpha {SECRET}.pdf",
        texts=[f"ISBN {ISBN_A} {SECRET} body text"],
    )
    paper = _job(
        tmp_path / "data" / "admin",
        "kbA",
        f"SYNTH Paper {SECRET}.pdf",
        texts=[f"DOI: {DOI_1} {SECRET}"],
        source_kind="paper",
    )
    for job in (book, paper):
        _entry_for(job)
        _offline(job, lookup, sim, index=index)
    _retry(index, lookup, sim)
    assert net.requests, "the retry pass should have made requests"
    for _service, req in net.requests:
        blob = unquote(str(req.url)) + " " + " ".join(f"{k}: {v}" for k, v in req.headers.items())
        assert SECRET not in blob, "a title or filename token left the machine"
        assert "@" not in blob, "no e-mail address may be sent"
        assert "mailto" not in blob
        ua = req.headers.get("user-agent", "")
        assert ua and "@" not in ua


def test_paper_uses_crossref_only(tmp_path, sim):
    net = Net(cr="hit", known_dois=(DOI_1,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    paper = _job(
        tmp_path / "data" / "admin",
        "kbA",
        "Synthetic Paper Title.pdf",
        texts=[f"DOI: {DOI_1}"],
        source_kind="paper",
    )
    _entry_for(paper)
    assert _offline(paper, lookup, sim, index=index) == "pending"
    assert _retry(index, lookup, sim) == ["final"]
    assert net.ol_requests() == []
    crs = net.cr_requests()
    assert len(crs) == 1
    assert DOI_1 in unquote(str(crs[0].url))
    bib = _bib_of(paper)
    assert bib["status"] == "final"
    assert bib["doi"] == DOI_1
    assert "isbn" not in bib


def test_cached_identifier_needs_no_pending_at_ingest(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    a = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    b = _job(
        tmp_path / "data" / "other", "kbB", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    for job in (a, b):
        _entry_for(job)
    _offline(a, lookup, sim, index=index)
    assert _retry(index, lookup, sim) == ["final"]
    assert len(net.ol_requests()) == 1
    # The cache now holds a hit for ISBN_A: a later ingest of the same ISBN is final at once.
    assert _offline(b, lookup, sim, index=index) == "final"
    assert len(net.ol_requests()) == 1, (
        "the persistent cache keyed by ISBN must answer the second KB"
    )
    assert _bib_of(b)["sources"]["title"] == "openlibrary"
    assert index.entries() == []
    assert (tmp_path / "lookup.sqlite").is_file()


# ----------------------------------------------------------------- source priority


def test_cip_outranks_open_library(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[CIP_TEXT])
    _entry_for(job)
    assert _offline(job, lookup, sim, index=index) == "pending"
    assert _bib_of(job)["sources"]["title"] == "cip"
    assert _bib_of(job)["title"] == "合成教材"
    assert _retry(index, lookup, sim) == ["final"]
    bib = _bib_of(job)
    assert bib["sources"]["title"] == "cip", "CIP outranks an accepted OL record"
    assert bib["title"] == "合成教材"
    assert bib["isbn"] == ISBN_A


def test_ocr_title_outranks_filename_and_open_library_outranks_ocr(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin",
        "kbA",
        "Synthetic Title Alpha.pdf",
        texts=[f"ISBN {ISBN_A}"],
        ocr_titles=("Synthetic Title Alpha",),
    )
    _entry_for(job)
    assert _offline(job, lookup, sim, index=index) == "pending"
    assert _bib_of(job)["sources"]["title"] == "ocr"
    assert _retry(index, lookup, sim) == ["final"]
    assert _bib_of(job)["sources"]["title"] == "openlibrary"


# ----------------------------------------------------------------- workspace and clobbering


def test_bib_lands_only_in_its_own_workspace_kb(tmp_path, sim):
    name = "SYNTH Shared Name Eta.pdf"
    ws = tmp_path / "data" / "u" / "1" / "abcd1234"
    admin = tmp_path / "data" / "admin"
    a = _job(ws, "kbA", name, kb_key="u/1/abcd1234/kbA")
    b = _job(admin, "kbA", name, sha="b" * 64)
    _entry_for(a)
    _entry_for(b)
    admin_before = (admin / "kbA" / "doc_meta.json").read_bytes()
    lookup = _lookup(tmp_path)
    assert _offline(a, lookup, sim) == "final"
    assert (admin / "kbA" / "doc_meta.json").read_bytes() == admin_before
    assert "bib" not in _entry(b)
    ws_after_a = (ws / "kbA" / "doc_meta.json").read_bytes()
    assert _offline(b, lookup, sim) == "final"
    assert (ws / "kbA" / "doc_meta.json").read_bytes() == ws_after_a
    assert "bib" in _entry(b)


def test_existing_stage_c_bib_is_kept(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    existing = {
        "display_label": "既有书名",
        "title": "既有书名",
        "isbn": ISBN_A,
        "sources": {"title": "cip", "isbn": "cip"},
    }
    _set_bib(job, existing)
    assert _offline(job, lookup, sim, index=index) == "kept_existing"
    assert _retry(index, lookup, sim) == []
    assert _bib_of(job) == existing
    assert net.requests == []
    assert index.entries() == []


def test_user_override_is_kept(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    user = {"display_label": "用户书名", "title": "用户书名", "sources": {"title": "user"}}
    _set_bib(job, user)
    assert _offline(job, lookup, sim, index=index) == "kept_existing"
    assert _retry(index, lookup, sim) == []
    assert _bib_of(job) == user
    assert net.requests == []


def test_replacement_recomputes_the_old_bib(tmp_path, sim):
    base = tmp_path / "data" / "admin"
    old = _job(base, "kbA", "SYNTH Old Replaced Theta.pdf", sha="c" * 64)
    _entry_for(old)
    _set_bib(
        old, {"display_label": "旧书名", "title": "旧书名", "sources": {"title": "openlibrary"}}
    )
    job = _job(
        base,
        "kbA",
        "SYNTH New Replacement Iota.pdf",
        texts=["SYNTH no identifiers"],
        sha="d" * 64,
        replaces="SYNTH Old Replaced Theta.pdf",
        replaces_sha256="c" * 64,
    )
    _ingest().write_doc_meta(
        job
    )  # real merge: carries the old entry's keys over and drops the old key
    assert _offline(job, _lookup(tmp_path), sim) == "final"
    bib = _bib_of(job)
    assert "旧书名" not in bib["display_label"]
    assert "SYNTH New Replacement Iota" in bib["display_label"]
    assert "SYNTH Old Replaced Theta.pdf" not in _meta(job)


def test_replacement_keeps_user_override_fields_and_refreshes_the_rest(tmp_path, sim):
    base = tmp_path / "data" / "admin"
    old = _job(base, "kbA", "SYNTH Old User Lambda.pdf", sha="e" * 64)
    _entry_for(old)
    _set_bib(
        old,
        {
            "display_label": "用户书名",
            "title": "用户书名",
            "isbn": ISBN_A,
            "sources": {"title": "user", "isbn": "openlibrary"},
        },
    )
    job = _job(
        base,
        "kbA",
        "SYNTH Replacement Kappa.pdf",
        texts=["SYNTH no identifiers"],
        sha="f" * 64,
        replaces="SYNTH Old User Lambda.pdf",
        replaces_sha256="e" * 64,
    )
    _ingest().write_doc_meta(job)  # real merge carries the old bib into the new entry
    assert _offline(job, _lookup(tmp_path), sim) == "final"
    bib = _bib_of(job)
    assert bib["title"] == "用户书名"
    assert bib["sources"]["title"] == "user"
    assert "用户书名" in bib["display_label"]
    assert "isbn" not in bib, "the replaced document's open-library ISBN is refreshed away"
    assert "SYNTH Old User Lambda.pdf" not in _meta(job)


# ----------------------------------------------------------------- write rules and isolation


def test_bib_only_after_the_doc_meta_entry_exists(tmp_path, sim):
    base = tmp_path / "data" / "admin"
    other = _job(base, "kbA", "SYNTH Other Kappa.pdf")
    _entry_for(other)
    job = _job(base, "kbA", "SYNTH Unrecorded Lambda.pdf")  # raw file exists, no entry yet
    meta_path = job.kb_dir / "doc_meta.json"
    before = meta_path.read_bytes()
    with pytest.raises(ValueError):
        _offline(job, _lookup(tmp_path), sim)
    assert meta_path.read_bytes() == before
    assert "SYNTH Unrecorded Lambda.pdf" not in _meta(job)


def test_bib_write_waits_for_doc_meta_lock(tmp_path, sim):
    """Behavioural: a write must wait while another holder holds doc_meta_lock(kb_base)."""
    publish = _need(PUBLISH)
    job = _job(tmp_path / "data" / "admin", "kbA", "SYNTH Locked Mu.pdf")
    _entry_for(job)
    result: dict = {}
    done = threading.Event()

    def run():
        try:
            result["out"] = _offline(job, _lookup(tmp_path), sim)
        except BaseException as exc:  # reported by the assertions below
            result["exc"] = exc
        finally:
            done.set()

    with publish.doc_meta_lock(job.kb_base):
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        assert not done.wait(0.5), (
            "bib write must wait while doc_meta_lock is held by another holder"
        )
    assert done.wait(20), "bib write did not finish after the lock was released"
    assert "exc" not in result, result.get("exc")
    assert result["out"] == "final"


def test_pending_index_is_the_only_enumeration(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    # A pending bib exists in doc_meta but the document was never registered in the index.
    _set_bib(
        job,
        {
            "status": "pending",
            "attempts": 0,
            "next_attempt_at": T0,
            "title": "Synthetic Title Alpha",
        },
    )
    assert _retry(index, lookup, sim) == []
    assert net.requests == [], (
        "retry_pending must not scan workspaces; only the index is enumerated"
    )


def test_index_writes_reload_before_mutate(tmp_path, sim):
    net = Net(ol="down")
    lookup = _lookup(tmp_path, net)
    path = tmp_path / "bib_pending.json"
    stale_a = _bib().PendingBibIndex(path)
    stale_b = _bib().PendingBibIndex(path)  # both handles load before either writes
    j1 = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Book One.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    j2 = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Book Two.pdf", texts=[f"ISBN {ISBN_B}"]
    )
    for job in (j1, j2):
        _entry_for(job)
    _offline(j1, lookup, sim, index=stale_a)
    _offline(j2, lookup, sim, index=stale_b)
    names = sorted(e["raw_name"] for e in _bib().PendingBibIndex(path).entries())
    assert names == sorted([j1.raw_name, j2.raw_name]), (
        "a stale handle must not drop another writer's entry"
    )


def test_disabled_setting_writes_nothing(tmp_path, sim):
    net = Net(ol="hit", known_isbns=(ISBN_A,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    bib = _bib()
    settings = bib.BibSettings.from_dict({"enabled": False})
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    _entry_for(job)
    before = job.kb_dir.joinpath("doc_meta.json").read_bytes()
    assert (
        bib.write_bib(
            job, lookup=lookup, clock=sim, allow_network=False, index=index, settings=settings
        )
        == "disabled"
    )
    assert bib.retry_pending(index, lookup=lookup, clock=sim, settings=settings) == []
    assert bib.make_write_bib_step(lookup, clock=sim, index=index, settings=settings)(job) is None
    assert job.kb_dir.joinpath("doc_meta.json").read_bytes() == before
    assert net.requests == []
    assert index.entries() == []


def test_review_reasons_are_the_fixed_strings(tmp_path, sim):
    net = Net(ol="hit", cr="hit", known_isbns=(ISBN_A,), known_dois=(DOI_1,))
    lookup = _lookup(tmp_path, net)
    index = _index(tmp_path)
    base = tmp_path / "data" / "admin"
    jobs = [
        _job(base, "kbA", "SYNTHFallback Primer (books.example-library.test).pdf"),
        _job(base, "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]),
        _job(
            base, "kbA", "Synthetic Paper Title.pdf", texts=[f"DOI: {DOI_1}"], source_kind="paper"
        ),
    ]
    for job in jobs:
        _entry_for(job)
        _offline(job, lookup, sim, index=index)
    assert _retry(index, lookup, sim) == ["final", "final"]
    reasons = []
    for job in jobs:
        bib = _bib_of(job)
        assert bib["status"] == "final"
        assert isinstance(bib["review"], list)
        reasons.extend(bib["review"])
    assert set(reasons) <= ALLOWED_REVIEW, sorted(set(reasons) - ALLOWED_REVIEW)


def test_bib_step_failure_does_not_fail_ingest(tmp_path):
    ingest = _ingest()
    job = _job(
        tmp_path / "data" / "admin", "kbA", "Synthetic Title Alpha.pdf", texts=[f"ISBN {ISBN_A}"]
    )
    calls: list[str] = []

    def boom(_job):
        raise RuntimeError("synthetic bib failure")

    steps = ingest.StepSet(
        import_cache=_noop,
        assemble=_noop,
        add_documents=_noop,
        write_doc_meta=ingest.write_doc_meta,
        write_manifest=lambda j: calls.append("manifest"),
        write_bib=boom,
    )
    ingest.ingest_document(job, steps)  # must not raise
    assert calls == ["manifest"]
    assert job.raw_path.is_file()
    from deeptutor.knowledge.document_registry import document_id_for_path

    assert document_id_for_path(job.kb_dir / "metadata.json", job.raw_name) in _meta(job)
