"""Bibliographic step: wiring, settings, index and retry corners (offline only)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import socket
from types import SimpleNamespace

import httpx
import pytest

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.ocr_incremental import bib, config, service
from deeptutor.services.ocr_incremental import clock as clock_module
from deeptutor.services.ocr_incremental.ingest import (
    IngestJob,
    StepSet,
    ingest_document,
    write_doc_meta,
)
from deeptutor.services.ocr_incremental.steps import ProductionSteps
from deeptutor.services.rag import book_meta_lookup as lk
from tests._support.clock import SimClock
from tests._support.document_registry import register_documents

ISBN = "9787111000013"
T0 = 1_700_000_000.0
_REAL_OL = lk.OpenLibraryClient
_REAL_CR = lk.CrossrefClient


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def blocked(*a, **k):
        raise OSError("network blocked")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(
        lk,
        "time",
        SimpleNamespace(monotonic=lambda: 0.0, sleep=lambda seconds: None),
    )


def make_job(
    base, kb_id="kb", name="Synthetic Title Alpha.pdf", *, text=f"ISBN {ISBN}", kb_key=None, **kw
):
    from deeptutor.access.account import get_current_user

    kw.setdefault("owner", get_current_user().id)
    raw = base / kb_id / "raw" / name
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(b"SYNTH")
    register_documents(base / kb_id / "metadata.json", [name])
    ocr = base / "_ocr" / f"{abs(hash((str(base), kb_id, name)))}.json"
    ocr.parent.mkdir(parents=True, exist_ok=True)
    page = {
        "page_index": 0,
        "elements": [{"category": "text", "content": text, "bbox": [0, 0, 1, 1]}],
    }
    ocr.write_text(json.dumps({"pages": [page]}), encoding="utf-8")
    job = IngestJob(
        kb_id=kb_id,
        kb_base=base,
        raw_name=name,
        sha256="a" * 64,
        source_pdf=base / "_none.pdf",
        ocr_pages_path=ocr,
        tags=[],
        discipline="synthetic",
        source_kind="textbook",
        upload_refs=[{"file_id": "f1", "filename": name}],
        kb_key=kb_key,
        **kw,
    )
    write_doc_meta(job)
    return job


def bib_of(job):
    document_id = document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)
    return json.loads((job.kb_dir / "doc_meta.json").read_text(encoding="utf-8"))[document_id].get(
        "bib"
    )


def mock_clients(down: bool, hits=()):
    def handler(req):
        if down:
            raise httpx.ConnectError("down", request=req)
        isbn = req.url.params["bibkeys"].split(":", 1)[1]
        if isbn in hits:
            return httpx.Response(
                200,
                json={
                    f"ISBN:{isbn}": {
                        "title": "Synthetic Title Alpha",
                        "authors": [{"name": "Ada Synthetic"}],
                        "publishers": [{"name": "Synthetic Press"}],
                        "publish_date": "2020",
                        "isbn_13": [isbn],
                        "isbn_10": [],
                    }
                },
            )
        return httpx.Response(200, json={})

    transport = httpx.MockTransport(handler)
    return (lambda: _REAL_OL(transport, max_retries=0)), (
        lambda: _REAL_CR(transport, max_retries=0)
    )


def test_settings_from_dict_validation():
    s = bib.BibSettings.from_dict({"backoff_s": [1, 2], "max_attempts": 2})
    assert s.backoff_s == (1, 2) and s.max_attempts == 2
    for bad in (
        {"backoff_s": []},
        {"backoff_s": ["x"]},
        {"max_attempts": True},
        {"max_attempts": "5"},
    ):
        with pytest.raises(ValueError):
            bib.BibSettings.from_dict(bad)
    with pytest.raises(ValueError):
        bib.BibSettings.from_dict([])


def test_load_bib_settings(tmp_path):
    assert config.load_bib_settings(tmp_path / "absent.json").enabled is True
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"bib": {"enabled": False, "max_attempts": 3}}), encoding="utf-8")
    got = config.load_bib_settings(path)
    assert got.enabled is False and got.max_attempts == 3
    path.write_text(json.dumps({"bib": {"max_attempts": 99}}), encoding="utf-8")
    with pytest.raises(ValueError):
        config.load_bib_settings(path)


def test_production_steps_wiring(tmp_path):
    assert ProductionSteps().step_set().write_bib is None
    calls = []
    steps = ProductionSteps(bib_step=calls.append)
    assert steps.step_set().write_bib is not None
    job = make_job(tmp_path)
    steps.write_bib(job)
    job.reindex = True
    steps.write_bib(job)  # a page-retry re-index never rewrites the bib
    assert len(calls) == 1


def test_ingest_document_runs_bib_after_manifest_and_swallows_errors(tmp_path):
    order = []
    job = make_job(tmp_path)

    def boom(_):
        order.append("bib")
        raise RuntimeError("x")

    steps = StepSet(
        import_cache=lambda j: order.append("a"),
        assemble=lambda j: order.append("b"),
        add_documents=lambda j: order.append("c"),
        write_doc_meta=lambda j: order.append("d"),
        write_manifest=lambda j: order.append("e"),
        write_bib=boom,
    )
    ingest_document(job, steps)
    assert order == ["a", "b", "c", "d", "e", "bib"]


def test_index_remove_is_narrowed_by_workspace(tmp_path):
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    index.add({"raw_name": "a.pdf", "kb_key": "u/1/x/kb", "kb_base": "/w1", "kb_id": "kb"})
    index.add({"raw_name": "a.pdf", "kb_key": None, "kb_base": "/w2", "kb_id": "kb"})
    index.add(
        {"raw_name": "a.pdf", "kb_key": None, "kb_base": "/w2", "kb_id": "kb"}
    )  # same identity: replaced
    assert len(index.entries()) == 2
    assert index.remove("a.pdf", kb_key="u/1/x/kb", kb_base="/w1", kb_id="kb") == 1
    assert [e["kb_base"] for e in index.entries()] == ["/w2"]
    assert index.remove("a.pdf") == 1
    assert index.remove("a.pdf") == 0 and index.entries() == []


def test_index_corrupt_file_is_quarantined_once(tmp_path):
    path = tmp_path / "bib_pending.json"
    path.write_text("{nope", encoding="utf-8")
    index = bib.PendingBibIndex(path)
    assert index.entries() == [] and index.entries() == []
    assert len(list(tmp_path.glob("bib_pending.json.bad-*"))) == 1 and not path.exists()
    index.add({"raw_name": "a.pdf", "kb_base": "/w", "kb_id": "kb"})  # starts empty, usable
    assert len(index.entries()) == 1


def test_replacement_drops_the_old_pending_entry(tmp_path):
    cache = lk.LookupCache(tmp_path / "c.sqlite")
    lookup = bib.BibLookup(cache=cache)
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    sim = SimClock(T0)
    old = make_job(tmp_path / "w", name="Old Book.pdf")
    assert (
        bib.write_bib(old, lookup=lookup, clock=sim, allow_network=False, index=index) == "pending"
    )
    new = make_job(tmp_path / "w", name="New Book.pdf", text="SYNTH none", replaces="Old Book.pdf")
    assert bib.write_bib(new, lookup=lookup, clock=sim, allow_network=False, index=index) == "final"
    assert index.entries() == []


def test_allow_network_true_resolves_once_and_failure_stays_pending(tmp_path):
    make_ol, make_cr = mock_clients(down=True)
    lookup = bib.BibLookup(cache=lk.LookupCache(tmp_path / "c.sqlite"), ol=make_ol(), cr=make_cr())
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    job = make_job(tmp_path / "w")
    out = bib.write_bib(job, lookup=lookup, clock=SimClock(T0), allow_network=True, index=index)
    assert out == "pending"
    got = bib_of(job)
    assert (
        got["attempts"] == 1
        and got["last_error"] == "network_error"
        and got["next_attempt_at"] == T0 + 60
    )


def test_custom_max_attempts_exhausts_early(tmp_path):
    make_ol, make_cr = mock_clients(down=True)
    lookup = bib.BibLookup(cache=lk.LookupCache(tmp_path / "c.sqlite"), ol=make_ol(), cr=make_cr())
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    settings = bib.BibSettings.from_dict({"max_attempts": 2, "backoff_s": [10]})
    sim = SimClock(T0)
    job = make_job(tmp_path / "w")
    bib.write_bib(
        job, lookup=lookup, clock=sim, allow_network=False, index=index, settings=settings
    )
    assert bib.retry_pending(index, lookup=lookup, clock=sim, settings=settings) == ["pending"]
    assert bib_of(job)["next_attempt_at"] == T0 + 10
    sim.set(T0 + 10)
    assert bib.retry_pending(index, lookup=lookup, clock=sim, settings=settings) == ["final"]
    assert "lookup_unavailable" in bib_of(job)["review"]
    assert index.entries() == []


def test_retry_drops_entry_whose_document_is_gone(tmp_path):
    lookup = bib.BibLookup(cache=lk.LookupCache(tmp_path / "c.sqlite"))
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    job = make_job(tmp_path / "w")
    bib.write_bib(job, lookup=lookup, clock=SimClock(T0), allow_network=False, index=index)
    (job.kb_dir / "doc_meta.json").unlink()
    assert bib.retry_pending(index, lookup=lookup, clock=SimClock(T0)) == ["kept_existing"]
    assert index.entries() == []


def test_run_bib_retries_idle_builds_no_client(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("no client may be built while nothing is pending")

    monkeypatch.setattr(lk, "OpenLibraryClient", boom)
    monkeypatch.setattr(lk, "CrossrefClient", boom)
    assert config.run_bib_retries(tmp_path, settings=bib.BibSettings()) == []
    assert config.run_bib_retries(tmp_path, settings=bib.BibSettings(enabled=False)) == []


def test_run_bib_retries_end_to_end_with_workspace_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(clock_module, "time", SimpleNamespace(time=lambda: T0))
    make_ol, make_cr = mock_clients(down=False, hits={ISBN})
    monkeypatch.setattr(lk, "OpenLibraryClient", lambda *a, **k: make_ol())
    monkeypatch.setattr(lk, "CrossrefClient", lambda *a, **k: make_cr())
    settings = bib.BibSettings.from_dict({"lookup_cache": str(tmp_path / "shared.sqlite")})
    job = make_job(tmp_path / "w")
    step = config.build_bib_step(tmp_path, settings)
    step(job)
    assert bib_of(job)["status"] == "pending"
    assert [e["raw_name"] for e in config.bib_index(tmp_path).entries()] == [job.raw_name]
    outcomes = config.run_bib_retries(tmp_path, clock=SimClock(T0 + 1), settings=settings)
    assert outcomes == ["final"]
    assert bib_of(job)["sources"]["title"] == "openlibrary"
    assert config.bib_index(tmp_path).entries() == []


def test_build_bib_step_disabled_writes_nothing(tmp_path):
    job = make_job(tmp_path / "w")
    config.build_bib_step(tmp_path, bib.BibSettings(enabled=False))(job)
    assert bib_of(job) is None


def test_service_hook_is_quiet_without_state_and_survives_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_state_dir", None)
    service._run_bib_retries()  # no state dir: nothing happens
    monkeypatch.setattr(service, "_state_dir", tmp_path)

    def boom(_, **kw):
        raise RuntimeError("x")

    monkeypatch.setattr(config, "run_bib_retries", boom)
    service._run_bib_retries()  # logged, not raised
    calls = []
    monkeypatch.setattr(config, "run_bib_retries", lambda d, **kw: calls.append((d, kw)) or [])
    service._run_bib_retries()
    assert calls[0][0] == tmp_path and calls[0][1]["stop"] is service.stop_requested
    monkeypatch.setattr(service, "_runner", service.UnconfiguredRunner())
    service._run_retries()  # the OCR tick's retries never run the bib round
    assert len(calls) == 1


def test_retry_round_cap_takes_oldest_due_first_and_nothing_starves(tmp_path):
    make_ol, make_cr = mock_clients(down=True)
    lookup = bib.BibLookup(cache=lk.LookupCache(tmp_path / "c.sqlite"), ol=make_ol(), cr=make_cr())
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    isbns = [ISBN, "9787111000020", "9787111000051"]
    jobs = []
    for i, isbn in enumerate(
        isbns
    ):  # written in order, the last one is the oldest in the index order reversed
        job = make_job(tmp_path / "w", name=f"Book {i}.pdf", text=f"ISBN {isbn}")
        bib.write_bib(
            job, lookup=lookup, clock=SimClock(T0 + (2 - i)), allow_network=False, index=index
        )
        jobs.append(job)
    sim = SimClock(T0 + 10)
    assert bib.retry_pending(index, lookup=lookup, clock=sim, max_entries=2) == [
        "not_due",
        "pending",
        "pending",
    ]
    assert [bib_of(j)["attempts"] for j in jobs] == [0, 1, 1]
    # the skipped entry is now the oldest due one and goes first
    sim.set(T0 + 10)
    assert bib.retry_pending(index, lookup=lookup, clock=sim, max_entries=1) == [
        "pending",
        "not_due",
        "not_due",
    ]
    assert bib_of(jobs[0])["attempts"] == 1


def test_max_per_round_setting():
    assert bib.BibSettings().max_per_round == 20
    assert bib.BibSettings.from_dict({"max_per_round": 3}).max_per_round == 3
    for bad in (0, True, "3"):
        with pytest.raises(ValueError):
            bib.BibSettings.from_dict({"max_per_round": bad})


def test_pending_bib_with_user_fields_is_finalized_keeping_them(tmp_path):
    make_ol, make_cr = mock_clients(down=False, hits={ISBN})
    lookup = bib.BibLookup(cache=lk.LookupCache(tmp_path / "c.sqlite"), ol=make_ol(), cr=make_cr())
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    sim = SimClock(T0)
    job = make_job(tmp_path / "w")
    assert (
        bib.write_bib(job, lookup=lookup, clock=sim, allow_network=False, index=index) == "pending"
    )
    path = job.kb_dir / "doc_meta.json"
    meta = json.loads(path.read_text(encoding="utf-8"))
    cur = meta[document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)]["bib"]
    cur.update({"title": "用户书名", "display_label": "用户书名"})
    cur["sources"] = {**cur.get("sources", {}), "title": "user"}
    path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    assert bib.retry_pending(index, lookup=lookup, clock=sim) == ["final"]
    final = bib_of(job)
    assert final["status"] == "final" and "attempts" not in final and "next_attempt_at" not in final
    assert final["title"] == "用户书名" and final["sources"]["title"] == "user"
    assert "用户书名" in final["display_label"]
    assert index.entries() == []
