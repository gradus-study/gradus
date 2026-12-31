"""Bibliographic step: error classes, retries, index locking and replacement (offline only)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
import socket
import stat
import threading
from types import SimpleNamespace
from urllib.parse import unquote

import httpx
import pytest

from deeptutor.knowledge.document_registry import document_id_for_path
from deeptutor.services.ocr_incremental import bib, config
from deeptutor.services.ocr_incremental.ingest import IngestJob, write_doc_meta
from deeptutor.services.ocr_incremental.steps import ProductionSteps
from deeptutor.services.rag import book_meta_lookup as lk
from deeptutor.services.rag.book_meta_publish import doc_meta_lock
from tests._support.clock import SimClock
from tests._support.document_registry import register_documents
from tests._support.timing import HANG_GUARD_S, eventually

ISBN = "9787111000013"
ISBN2 = "9787111000020"
DOI = "10.1000/syn.2020.001"
T0 = 1_700_000_000.0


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


class Net:
    def __init__(self, *, down=False, isbns=(), dois=()):
        self.down, self.isbns, self.dois = down, set(isbns), set(dois)
        self.requests: list[httpx.Request] = []

    def handler(self, req):
        self.requests.append(req)
        if self.down:
            raise httpx.ConnectError("down", request=req)
        if "bibkeys" in req.url.params:
            isbn = req.url.params["bibkeys"].split(":", 1)[1]
            if isbn in self.isbns:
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
        doi = unquote(req.url.path).split("/works/", 1)[1]
        if doi.lower() in self.dois:
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "message": {
                        "DOI": doi,
                        "title": ["Synthetic Paper Title"],
                        "container-title": ["Synthetic Journal"],
                        "issued": {"date-parts": [[2020]]},
                        "author": [{"family": "Synthetic", "given": "Ada"}],
                        "type": "journal-article",
                    },
                },
            )
        return httpx.Response(404, json={})

    def lookup(self, tmp_path, **kw):
        transport = httpx.MockTransport(self.handler)
        return bib.BibLookup(
            cache=lk.LookupCache(tmp_path / "lookup.sqlite"),
            ol=lk.OpenLibraryClient(transport, max_retries=0),
            cr=lk.CrossrefClient(transport, max_retries=0),
            **kw,
        )


def raw_job(
    base,
    kb_id="kb",
    name="Synthetic Title Alpha.pdf",
    *,
    text=f"ISBN {ISBN}",
    source_kind="upload",
    kb_key=None,
    sha="a" * 64,
    tags=None,
    discipline="",
    **kw,
):
    """A job as the runner builds it (generic source_kind, no tags), doc_meta not yet written."""
    from deeptutor.access.account import get_current_user

    kw.setdefault("owner", get_current_user().id)
    raw = base / kb_id / "raw" / name
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(b"SYNTH")
    register_documents(base / kb_id / "metadata.json", [name])
    ocr = base / "_ocr" / f"{kb_id}-{name}-{sha[:4]}.json"
    ocr.parent.mkdir(parents=True, exist_ok=True)
    page = {
        "page_index": 0,
        "elements": [{"category": "text", "content": text, "bbox": [0, 0, 1, 1]}],
    }
    ocr.write_text(json.dumps({"pages": [page]}), encoding="utf-8")
    return IngestJob(
        kb_id=kb_id,
        kb_base=base,
        raw_name=name,
        sha256=sha,
        source_pdf=base / "_staged.pdf",
        ocr_pages_path=ocr,
        tags=list(tags or []),
        discipline=discipline,
        source_kind=source_kind,
        upload_refs=[{"file_id": "f-" + sha[:4], "filename": name}],
        kb_key=kb_key,
        **kw,
    )


def set_purpose(base, kb_id, purpose):
    base.mkdir(parents=True, exist_ok=True)
    config = {"knowledge_bases": {kb_id: {"purpose": purpose}}}
    (base / "kb_config.json").write_text(json.dumps(config), encoding="utf-8")


def stored(job):
    write_doc_meta(job)
    return job


def meta(job):
    return json.loads((job.kb_dir / "doc_meta.json").read_text(encoding="utf-8"))


def bib_of(job):
    return meta(job)[document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)].get("bib")


def set_bib(job, value):
    data = meta(job)
    data[document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)]["bib"] = value
    (job.kb_dir / "doc_meta.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8"
    )


def pending(job, net, tmp_path, sim=None, **kw):
    sim = sim or SimClock(T0)
    lookup = net.lookup(tmp_path)
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    assert (
        bib.write_bib(job, lookup=lookup, clock=sim, allow_network=False, index=index, **kw)
        == "pending"
    )
    return lookup, index, sim


# ------------------------------------------------------------------ classification


def test_upload_in_a_textbook_kb_is_a_book_and_reaches_doc_meta(tmp_path):
    net = Net()
    lookup = net.lookup(tmp_path)
    steps = ProductionSteps(bib_step=bib.make_write_bib_step(lookup, clock=SimClock(T0)))
    set_purpose(tmp_path / "w", "kb_textbooks", "textbook")
    job = raw_job(tmp_path / "w", "kb_textbooks")
    steps.write_doc_meta(job)
    steps.write_bib(job)
    assert (
        meta(job)[document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)]["source_kind"]
        == "textbook"
    )
    assert bib_of(job)["kind"] == "book"


def test_upload_in_a_literature_kb_is_a_paper_and_reaches_crossref(tmp_path):
    net = Net(dois={DOI.lower()})
    lookup = net.lookup(tmp_path)
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    steps = ProductionSteps(
        bib_step=bib.make_write_bib_step(lookup, clock=SimClock(T0), index=index)
    )
    set_purpose(tmp_path / "w", "kb_papers_a", "literature")
    job = raw_job(tmp_path / "w", "kb_papers_a", "Synthetic Paper Title.pdf", text=f"DOI: {DOI}")
    steps.write_doc_meta(job)
    steps.write_bib(job)
    assert (
        meta(job)[document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)]["source_kind"]
        == "literature"
    )
    assert bib_of(job)["status"] == "pending" and net.requests == []
    assert bib.retry_pending(index, lookup=lookup, clock=SimClock(T0 + 1)) == ["final"]
    assert [r.url.host for r in net.requests] == ["api.crossref.org"]
    assert bib_of(job)["doi"] == DOI


@pytest.mark.parametrize(
    ("purpose", "source_kind", "kind"),
    [
        ("textbook", "textbook", "book"),
        ("exam_prep", "textbook", "book"),
        ("manual", "manual", "manual"),
        ("literature", "literature", "paper"),
        ("contest", "contest", "other"),
        ("curriculum", "curriculum", "other"),
        ("exercise_bank", "upload", "book"),
        (["textbook"], "upload", "book"),
    ],
)
def test_the_kbs_declared_purpose_classifies_an_upload(tmp_path, purpose, source_kind, kind):
    set_purpose(tmp_path / "w", "my_kb", purpose)
    job = raw_job(tmp_path / "w", "my_kb")
    assert bib._candidates(job)["kind"] == kind
    bib.derive_classification(job)
    assert job.source_kind == source_kind


def test_unknown_kb_upload_is_a_book_unless_only_a_doi_is_found(tmp_path):
    book = raw_job(tmp_path / "w", "my_kb", text=f"ISBN {ISBN}")
    paper = raw_job(tmp_path / "w", "my_kb", "p.pdf", text=f"DOI: {DOI}", sha="b" * 64)
    assert bib._candidates(book)["kind"] == "book"
    assert bib._candidates(paper)["kind"] == "paper"


def test_classification_order_doc_meta_then_plan_then_kb_default(tmp_path):
    plan = tmp_path / "kb_plan.json"
    plan.write_text(
        json.dumps(
            {
                "kbs": {
                    "kb_textbooks": {
                        "documents": [
                            {
                                "raw_name": "a.pdf",
                                "sha256": "x",
                                "source_kind": "literature",
                                "tags": ["T"],
                                "discipline": "D",
                            },
                            {
                                "raw_name": "b.pdf",
                                "sha256": "y",
                                "source_kind": "literature",
                                "tags": ["T"],
                                "discipline": "D",
                            },
                            {"raw_name": "c.pdf", "sha256": "z"},
                        ]
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    base = tmp_path / "w"
    set_purpose(base, "kb_textbooks", "textbook")
    existing = raw_job(
        base,
        "kb_textbooks",
        "a.pdf",
        source_kind="contest",
        tags=["E"],
        discipline="X",
        sha="c" * 64,
    )
    write_doc_meta(existing)
    entry_only = raw_job(base, "kb_textbooks", "a.pdf", sha="c" * 64)
    bib.derive_classification(entry_only, plan)  # doc_meta entry beats the plan
    assert (entry_only.source_kind, entry_only.tags, entry_only.discipline) == (
        "contest",
        ["E"],
        "X",
    )
    planned = raw_job(base, "kb_textbooks", "b.pdf", sha="d" * 64)
    bib.derive_classification(planned, plan)
    assert (planned.source_kind, planned.tags, planned.discipline) == ("literature", ["T"], "D")
    default = raw_job(base, "kb_textbooks", "c.pdf", sha="e" * 64)
    bib.derive_classification(default, plan)
    assert default.source_kind == "textbook"  # the KB default
    explicit = raw_job(
        base,
        "kb_textbooks",
        "d.pdf",
        source_kind="manual",
        tags=["q"],
        discipline="m",
        sha="f" * 64,
    )
    bib.derive_classification(explicit, plan)
    assert explicit.source_kind == "manual"
    unknown = raw_job(base, "my_kb", "e.pdf", sha="1" * 64)
    bib.derive_classification(unknown, plan)
    assert unknown.source_kind == "upload"


# ------------------------------------------------------------------ retries


def test_pdf_is_read_from_the_raw_file_not_the_staged_path(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(bib, "_read_pdf", lambda path: seen.append(path) or (None, {}))
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    bib.write_bib(job, lookup=Net().lookup(tmp_path), clock=SimClock(T0), allow_network=False)
    assert seen == [job.raw_path] and job.source_pdf not in seen


def test_retry_uses_the_stored_candidates_and_needs_no_source_files(tmp_path):
    net = Net(isbns={ISBN})
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    lookup, index, sim = pending(job, net, tmp_path)
    assert "cand" in index.entries()[0]
    job.ocr_pages_path.unlink()
    job.raw_path.unlink()
    assert bib.retry_pending(index, lookup=lookup, clock=sim) == ["final"]
    assert bib_of(job)["sources"]["title"] == "openlibrary"


def test_exhaustion_patches_the_current_bib(tmp_path):
    net = Net(down=True)
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    lookup, index, sim = pending(job, net, tmp_path)
    before = bib_of(job)
    job.ocr_pages_path.unlink()  # a re-merge from degraded data would change the record
    for _ in range(5):
        sim.set(bib_of(job).get("next_attempt_at", sim.now()))
        bib.retry_pending(index, lookup=lookup, clock=sim)
    final = bib_of(job)
    assert final["status"] == "final" and index.entries() == []
    assert final["review"] == ["no_bibliographic_source", "lookup_unavailable"]
    for key in ("attempts", "next_attempt_at", "last_error", "sha256"):
        assert key not in final
    assert {k: v for k, v in final.items() if k not in ("status", "review")} == {
        k: v for k, v in before.items() if k not in bib._PENDING_KEYS
    }


# ------------------------------------------------------------------ index removal under the lock


def test_index_removal_waits_for_doc_meta_lock(tmp_path):
    net = Net()
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    index.add(bib._entry_from_job(job))
    set_bib(job, {"title": "既有", "display_label": "既有"})  # final: kept_existing
    done = threading.Event()

    def run():
        bib.write_bib(
            job, lookup=net.lookup(tmp_path), clock=SimClock(T0), allow_network=False, index=index
        )
        done.set()

    with doc_meta_lock(job.kb_base):
        threading.Thread(target=run, daemon=True).start()
        assert not done.wait(0.5)
        assert len(index.entries()) == 1
    assert done.wait(20)
    assert index.entries() == []


def test_kept_branch_reverifies_before_removing(tmp_path):
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    index.add(bib._entry_from_job(job))
    set_bib(job, {"status": "pending", "attempts": 0, "next_attempt_at": T0, "title": "t"})
    bib._drop_verified(index, job, bib._not_pending)  # still pending under the lock: stays listed
    assert len(index.entries()) == 1


# ------------------------------------------------------------------ bounded rounds


def test_stop_and_budget_end_a_round_between_entries(tmp_path):
    net = Net(isbns={ISBN, ISBN2})
    sim = SimClock(T0)
    lookup = net.lookup(tmp_path)
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    jobs = [
        stored(
            raw_job(
                tmp_path / "w",
                name=f"Book {i}.pdf",
                text=f"ISBN {isbn}",
                source_kind="textbook",
                sha=str(i) * 64,
            )
        )
        for i, isbn in enumerate((ISBN, ISBN2))
    ]
    for job in jobs:
        bib.write_bib(job, lookup=lookup, clock=sim, allow_network=False, index=index)
    assert bib.retry_pending(index, lookup=lookup, clock=sim, stop=lambda: True) == [
        "not_due",
        "not_due",
    ]
    assert bib.retry_pending(index, lookup=lookup, clock=sim, budget_s=-1) == ["not_due", "not_due"]
    assert net.requests == []
    calls = iter([False, True])
    assert bib.retry_pending(index, lookup=lookup, clock=sim, stop=lambda: next(calls)) == [
        "final",
        "not_due",
    ]


def test_clients_are_bounded(tmp_path, monkeypatch):
    made = {}

    class Spy:
        def __init__(self, name, **kw):
            made[name] = kw
            self._http = httpx.Client()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._http.close()

    monkeypatch.setattr(lk, "OpenLibraryClient", lambda **kw: Spy("ol", **kw))
    monkeypatch.setattr(lk, "CrossrefClient", lambda **kw: Spy("cr", **kw))
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    index.add({"raw_name": "a.pdf", "kb_base": str(tmp_path), "kb_id": "kb", "kb_key": None})
    config.run_bib_retries(tmp_path, settings=bib.BibSettings())
    assert made["ol"]["max_retries"] == 1 and made["cr"]["max_retries"] == 1


def test_service_runs_the_bib_round_on_its_own_task(tmp_path, monkeypatch):
    import asyncio

    from deeptutor.services.ocr_incremental import service

    rounds = []
    monkeypatch.setattr(service, "_state_dir", tmp_path)
    monkeypatch.setattr(service, "RETRIES_EVERY_S", 0.01)
    monkeypatch.setattr(service, "_run_bib_retries", lambda: rounds.append(1))
    monkeypatch.setattr(service, "try_become_leader", lambda d: True)

    async def go():
        task = asyncio.get_running_loop().create_task(service._bib_loop())
        await eventually(lambda: len(rounds) >= 2)
        service._stop.set()
        await asyncio.wait_for(task, HANG_GUARD_S)

    try:
        asyncio.run(go())
    finally:
        service._stop.clear()


# ------------------------------------------------------------------ replacement


def test_old_index_entry_is_dropped_only_after_the_new_bib_is_written(tmp_path, monkeypatch):
    net = Net()
    base = tmp_path / "w"
    old = stored(raw_job(base, name="Old Book.pdf", sha="1" * 64, source_kind="textbook"))
    lookup, index, sim = pending(old, net, tmp_path)
    new = raw_job(
        base,
        name="New Book.pdf",
        text="SYNTH none",
        sha="2" * 64,
        source_kind="textbook",
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )
    write_doc_meta(new)
    monkeypatch.setattr(bib, "_candidates", lambda job: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        bib.write_bib(new, lookup=lookup, clock=sim, allow_network=False, index=index)
    assert [e["raw_name"] for e in index.entries()] == [
        "Old Book.pdf"
    ]  # the write failed: still listed


def test_failed_bib_step_on_a_replacement_does_not_keep_the_old_bib(tmp_path, monkeypatch):
    net = Net()
    base = tmp_path / "w"
    old = stored(raw_job(base, name="Old Book.pdf", sha="1" * 64, source_kind="textbook"))
    lookup, index, sim = pending(old, net, tmp_path)
    set_bib(old, {"display_label": "旧", "title": "旧", "sources": {"title": "openlibrary"}})
    new = raw_job(
        base,
        name="New Book.pdf",
        sha="2" * 64,
        source_kind="textbook",
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )
    write_doc_meta(new)
    assert (bib_of(new) or {}).get("title") is None  # write_doc_meta already drops it
    monkeypatch.setattr(bib, "_candidates", lambda job: (_ for _ in ()).throw(RuntimeError("boom")))
    step = bib.make_write_bib_step(lookup, clock=sim, index=index)
    with pytest.raises(RuntimeError):
        step(new)
    assert bib_of(new) is None


def test_disabled_bib_on_a_replacement_keeps_only_user_fields(tmp_path):
    base = tmp_path / "w"
    old = stored(raw_job(base, name="Old Book.pdf", sha="1" * 64, source_kind="textbook"))
    set_bib(
        old,
        {
            "display_label": "用户",
            "title": "用户",
            "publisher": "旧社",
            "isbn": ISBN,
            "sources": {"title": "user", "publisher": "openlibrary", "isbn": "ocr"},
        },
    )
    new = raw_job(
        base,
        name="New Book.pdf",
        sha="2" * 64,
        source_kind="textbook",
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )
    write_doc_meta(new)
    step = config.build_bib_step(tmp_path, bib.BibSettings(enabled=False))
    step(new)
    assert bib_of(new) == {"title": "用户", "display_label": "用户", "sources": {"title": "user"}}


# ------------------------------------------------------------------ corrupt index


def test_corrupt_index_never_blocks_the_offline_bib(tmp_path):
    path = tmp_path / "bib_pending.json"
    path.write_text("{nope", encoding="utf-8")
    index = bib.PendingBibIndex(path)
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    assert (
        bib.write_bib(
            job, lookup=Net().lookup(tmp_path), clock=SimClock(T0), allow_network=False, index=index
        )
        == "pending"
    )
    assert bib_of(job)["title"] == "Synthetic Title Alpha"
    assert len(list(tmp_path.glob("bib_pending.json.bad-*"))) == 1
    assert [e["raw_name"] for e in index.entries()] == [job.raw_name]


def test_a_failing_index_is_non_fatal(tmp_path):
    class Broken:
        def add(self, entry):
            raise OSError("disk")

        def remove(self, *a, **k):
            raise OSError("disk")

    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    assert (
        bib.write_bib(
            job,
            lookup=Net().lookup(tmp_path),
            clock=SimClock(T0),
            allow_network=False,
            index=Broken(),
        )
        == "pending"
    )
    assert bib_of(job)["status"] == "pending"


# ------------------------------------------------------------------ stock consistency


def test_new_label_is_disambiguated_against_existing_bibs(tmp_path):
    job = raw_job(
        tmp_path / "w",
        name="Synthetic Title Alpha.pdf",
        text="SYNTH b",
        source_kind="textbook",
        sha="2" * 64,
    )
    cand = bib._candidates(job)
    sibling = {"display_label": "Synthetic Title Alpha", "edition_num": 1}
    alone, _ = bib._merged_bib(cand, None, None, {}, [])
    assert alone["display_label"] == "Synthetic Title Alpha"
    got, _ = bib._merged_bib(cand, None, None, {"2" * 64: {"edition": "3"}}, [sibling])
    assert got["display_label"] == "Synthetic Title Alpha (3 ed.)"
    assert sibling == {
        "display_label": "Synthetic Title Alpha",
        "edition_num": 1,
    }  # others are not touched


def test_overrides_file_and_user_clears_use_the_stock_override_path(tmp_path):
    path = tmp_path / "overrides.json"
    sha = "1" * 64
    path.write_text(json.dumps({sha: {"publisher": "覆盖社", "year": ""}}), encoding="utf-8")
    settings = bib.BibSettings.from_dict({"overrides": str(path)})
    job = stored(raw_job(tmp_path / "w", text="SYNTH none", source_kind="textbook", sha=sha))
    assert (
        bib.write_bib(
            job,
            lookup=Net().lookup(tmp_path),
            clock=SimClock(T0),
            allow_network=False,
            settings=settings,
        )
        == "final"
    )
    got = bib_of(job)
    assert got["publisher"] == "覆盖社" and got["sources"]["publisher"] == "user"
    assert "year" not in got  # cleared by the override


# ------------------------------------------------------------------ LOW items


def test_duplicate_upload_keeps_retry_state(tmp_path):
    net = Net(down=True)
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    lookup, index, sim = pending(job, net, tmp_path)
    bib.retry_pending(index, lookup=lookup, clock=sim)
    before = bib_of(job)
    again = raw_job(tmp_path / "w", source_kind="textbook")
    write_doc_meta(again)
    assert (
        bib.write_bib(again, lookup=lookup, clock=sim, allow_network=False, index=index)
        == "pending"
    )
    after = bib_of(job)
    assert (after["attempts"], after["next_attempt_at"]) == (
        before["attempts"],
        before["next_attempt_at"],
    )


def test_malformed_and_implausible_entries_are_dropped(tmp_path):
    net = Net()
    path = tmp_path / "bib_pending.json"
    good = {"raw_name": "a.pdf", "kb_base": "relative/path", "kb_id": "kb", "kb_key": None}
    path.write_text(
        json.dumps(
            {
                "schema": "ocr_bib_pending",
                "version": 1,
                "entries": [
                    {"raw_name": "x.pdf"},
                    "junk",
                    good,
                    {"raw_name": "../b.pdf", "kb_base": str(tmp_path), "kb_id": "kb"},
                    {
                        "raw_name": "c.pdf",
                        "kb_base": str(tmp_path),
                        "kb_id": "kb",
                        "kb_key": "u/../x",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    index = bib.PendingBibIndex(path)
    assert len(index.entries())
    assert (
        bib.retry_pending(index, lookup=net.lookup(tmp_path), clock=SimClock(T0))
        == ["kept_existing"] * 3
    )
    assert index.entries() == [] and net.requests == []


def test_a_pending_bib_of_another_sha_is_not_touched(tmp_path):
    net = Net(isbns={ISBN})
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    lookup, index, sim = pending(job, net, tmp_path)
    assert bib_of(job)["sha256"] == job.sha256
    data = meta(job)
    data[document_id_for_path(job.kb_dir / "metadata.json", job.raw_name)]["bib"]["sha256"] = (
        "9" * 64
    )
    (job.kb_dir / "doc_meta.json").write_text(json.dumps(data), encoding="utf-8")
    snapshot = bib_of(job)
    assert bib.retry_pending(index, lookup=lookup, clock=sim) == ["kept_existing"]
    assert bib_of(job) == snapshot and index.entries() == []


def test_breaker_tripped_by_other_entries_costs_no_attempt(tmp_path):
    net = Net(down=True)
    sim = SimClock(T0)
    lookup = net.lookup(tmp_path)
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    jobs = []
    for i, isbn in enumerate(
        ("9787111000013", "9787111000020", "9787543000179", "9787111000051", "9787111000075")
    ):
        job = stored(
            raw_job(
                tmp_path / "w",
                name=f"B{i}.pdf",
                text=f"ISBN {isbn}",
                source_kind="textbook",
                sha=str(i) * 64,
            )
        )
        bib.write_bib(job, lookup=lookup, clock=sim, allow_network=False, index=index)
        jobs.append(job)
    assert all(bib._isbn_chain(e["cand"]) for e in index.entries())
    bib.retry_pending(index, lookup=lookup, clock=sim)
    last = bib_of(jobs[-1])
    assert last["last_error"] == "breaker_open" and last["attempts"] == 0
    assert last["next_attempt_at"] == T0 + 60  # the normal backoff, no attempt spent
    assert bib_of(jobs[0])["attempts"] == 1


def test_owner_comes_from_the_key_and_the_index_file_is_private(tmp_path, make_user):
    make_user("7")
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    entry = {
        "raw_name": "a.pdf",
        "kb_base": "/w",
        "kb_id": "kb",
        "kb_key": "u/7/abcd1234/kb",
        "owner": "0",
        "owner_role": "admin",
    }
    index.add(entry)
    assert stat.S_IMODE(os.stat(index.path).st_mode) == 0o600
    with pytest.raises(bib.BadEntry, match="conflicting"):
        bib._job_from_entry(index.entries()[0])
    entry["owner"] = "7"
    job = bib._job_from_entry(entry)
    assert (job.owner, job.owner_role) == ("7", "user")
    with pytest.raises(bib.BadEntry, match="unknown"):
        bib._job_from_entry(
            {"raw_name": "a.pdf", "kb_base": "/w", "kb_id": "kb", "kb_key": "kb", "owner": "0"}
        )


def test_workspace_key_must_match_the_kb_base_digest(make_user):
    import hashlib

    make_user("7")
    digest = hashlib.sha256(b"/w/kbs").hexdigest()[:8]
    ok = bib._job_from_entry(
        {"raw_name": "a.pdf", "kb_base": "/w/kbs", "kb_id": "kb", "kb_key": f"u/7/{digest}/kb"}
    )
    config._validate_entry(ok)
    forged = bib._job_from_entry(
        {"raw_name": "a.pdf", "kb_base": "/other", "kb_id": "kb", "kb_key": f"u/7/{digest}/kb"}
    )
    with pytest.raises(bib.BadEntry):
        config._validate_entry(forged)


def test_unknown_status_is_kept_only_pending_is_completed():
    assert bib._is_kept({"status": "weird", "title": "x"}) and bib._is_kept({"title": "x"})
    assert bib._is_kept({"status": "final"}) and not bib._is_kept({"status": "pending"})
    assert not bib._is_kept(None) and not bib._is_kept({})


def test_user_fields_the_merge_cannot_hold_are_carried_over(tmp_path):
    cand = bib._candidates(raw_job(tmp_path / "w", source_kind="textbook", text="SYNTH none"))
    prior = {
        "status": "pending",
        "series_note": "丛书",
        "custom": 1,
        "sources": {"series_note": "user", "custom": "user"},
    }
    out, _ = bib._merged_bib(cand, None, prior, {}, [])
    assert out["series_note"] == "丛书" and out["custom"] == 1
    assert out["sources"]["series_note"] == "user" and out["sources"]["custom"] == "user"


def test_a_missing_kb_directory_is_never_created(tmp_path):
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    import shutil

    shutil.rmtree(job.kb_dir)
    with pytest.raises(ValueError):
        bib.write_bib(job, lookup=Net().lookup(tmp_path), clock=SimClock(T0), allow_network=False)
    assert not job.kb_dir.exists()
    index = bib.PendingBibIndex(tmp_path / "bib_pending.json")
    index.add(bib._entry_from_job(job))
    assert bib.retry_pending(index, lookup=Net().lookup(tmp_path), clock=SimClock(T0)) == [
        "kept_existing"
    ]
    assert not job.kb_dir.exists() and index.entries() == []


def test_not_due_entries_are_skipped_before_doc_meta_is_read(tmp_path):
    net = Net(down=True)
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    lookup, index, sim = pending(job, net, tmp_path)
    bib.retry_pending(index, lookup=lookup, clock=sim)  # fails once: next attempt T0 + 60
    (job.kb_dir / "doc_meta.json").unlink()
    assert bib.retry_pending(index, lookup=lookup, clock=SimClock(T0 + 5)) == ["not_due"]
    assert len(index.entries()) == 1  # not even looked at


def test_pending_record_has_last_error_null_at_ingest(tmp_path):
    job = stored(raw_job(tmp_path / "w", source_kind="textbook"))
    pending(job, Net(), tmp_path)
    got = bib_of(job)
    assert "last_error" in got and got["last_error"] is None


def test_close_bib_caches_closes_and_forgets(tmp_path):
    settings = bib.BibSettings.from_dict({"lookup_cache": str(tmp_path / "s.sqlite")})
    cache = config._workspace_cache(settings, None)
    assert config._workspace_cache(settings, None) is cache
    config.close_bib_caches()
    assert config._bib_caches == {}
    with pytest.raises(lk.CacheError, match="closed"):
        cache.get("isbn", ISBN)
