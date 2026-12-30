"""The doc_meta lifecycle invariants of ``deeptutor.services.rag.doc_meta_page_count``.

Each test drives the real production writers end to end over synthetic PDFs:
the ingest ``write_doc_meta``, the bib step (``write_bib`` with the real
candidate extraction, offline), stage D ``publish``
and the backfill. No test starts from a hand-written bib that already holds a
digest or a ``status``: every such field was written by production code.
"""

from __future__ import annotations

import json
from pathlib import Path
import socket

import pytest

from deeptutor.knowledge.document_registry import document_id_for_path, register_library_document
from deeptutor.services.kb_catalog.page_count_backfill import PageCountBackfill
from deeptutor.services.ocr_incremental import bib as bib_mod
from deeptutor.services.ocr_incremental.ingest import IngestJob, write_doc_meta
from deeptutor.services.rag.book_meta_publish import publish
from deeptutor.services.rag.doc_meta_page_count import DocMetaPageCount
from tests._support.clock import SimClock

from .test_page_count_backfill import (
    file_digest,
    make_image_pdf,
    make_pdf,
    patch_index,
    read_meta,
    write_index,
)

TEXT = "Synthetic text layer " * 4


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    def blocked(*_args, **_kwargs):
        raise OSError("network blocked")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)


def _job(base: Path, name: str, pdf: Path, **extra) -> IngestJob:
    metadata = base / "kb" / "metadata.json"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    if not metadata.exists():
        metadata.write_text(
            json.dumps({"library_search_label": "synthetic-doc-meta"}),
            encoding="utf-8",
        )
    register_library_document(metadata, name)
    ocr = base.parent / f"ocr-{file_digest(pdf)[:8]}.json"
    page = {
        "page_index": 0,
        "elements": [{"category": "text", "content": TEXT, "bbox": [0, 0, 1, 1]}],
    }
    ocr.write_text(json.dumps({"pages": [page]}), encoding="utf-8")
    return IngestJob(
        kb_id="kb",
        kb_base=base,
        raw_name=name,
        sha256=file_digest(pdf),
        source_pdf=pdf,
        ocr_pages_path=ocr,
        tags=[],
        discipline="",
        source_kind="textbook",
        upload_refs=[{"file_id": "f-" + file_digest(pdf)[:6], "filename": name}],
        **extra,
    )


def _bib_step(enabled: bool = True, overrides: Path | None = None):
    return bib_mod.make_write_bib_step(
        bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        settings=bib_mod.BibSettings(enabled=enabled, overrides=overrides),
    )


def _ingest(job: IngestJob, *, step=None) -> None:
    """``write_doc_meta`` then the bib step, as ``ingest_document`` runs them."""
    write_doc_meta(job)
    (step or _bib_step())(job)


def test_metadata_is_not_written_before_the_raw_document_exists(tmp_path: Path) -> None:
    source = tmp_path / "staged.pdf"
    make_pdf(source, 1)
    job = _job(tmp_path / "kbs", "missing.pdf", source)

    with pytest.raises(ValueError, match="doc_meta is written only after the document"):
        write_doc_meta(job)

    assert not (job.kb_dir / "doc_meta.json").exists()


def _stage_d_record(name: str, sha: str, title: str) -> dict:
    return {
        "source_path": name,
        "sha256": sha,
        "kind": "book",
        "kb": "kb",
        "discipline": "",
        "display_label": title,
        "fields": {
            "title": {"value": title, "source": "cip", "confidence": "high"},
            "language": {"value": "en", "source": "cip", "confidence": "high"},
        },
    }


def _document_id(base: Path, name: str) -> str:
    return document_id_for_path(base / "kb" / "metadata.json", name)


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# ------------------------------------------------------------------ I1


def test_facts_keep_their_digest_through_every_bib_rebuild(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    digest = file_digest(pdf)

    _ingest(_job(base, name, pdf))
    entry = read_meta(kb)[name]
    assert entry["bib"]["status"] == "final"
    assert entry["bib"]["page_count"] == 3 and entry["bib"]["has_text_layer"] is True
    assert entry["sha256"] == digest and "sha256" not in entry["bib"]

    assert (
        publish(
            base,
            {("kb", _document_id(base, name)): _stage_d_record(name, digest, "Synthetic Beta")},
        )["written"]
        == 1
    )
    entry = read_meta(kb)[name]
    assert entry["bib"]["title"] == "Synthetic Beta"
    assert entry["bib"]["page_count"] == 3 and entry["bib"]["has_text_layer"] is True
    assert entry["sha256"] == digest and "sha256" not in entry["bib"]


# ------------------------------------------------------------------ I2


def test_a_changed_file_replaces_every_fact_and_an_unknown_one_goes_absent(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    first = make_pdf(kb / "raw" / name, 3, text=TEXT)
    _ingest(_job(base, name, first))
    assert read_meta(kb)[name]["bib"]["has_text_layer"] is True

    # The same path now holds blank pages: the length is measurable, the text layer is not.
    second = make_pdf(kb / "raw" / name, 4)
    assert DocMetaPageCount.pdf_facts(second).has_text_layer is None
    write_doc_meta(_job(base, name, second))

    entry = read_meta(kb)[name]
    assert entry["sha256"] == file_digest(second)
    assert entry["bib"] == {"page_count": 4}


# ------------------------------------------------------------------ I3


def test_the_same_digest_only_fills_missing_facts(tmp_path, monkeypatch, library_search):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    digest = file_digest(pdf)
    write_doc_meta(_job(base, name, pdf))
    metadata = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    metadata["library_search_label"] = library_search.fresh_label()
    metadata["file_hashes"] = {name: digest}
    (kb / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    # An index of the same digest that disagrees by two pages.
    version = write_index(kb, page_counts={name: 5}, digest=digest)
    patch_index(monkeypatch, version, {})
    before = (kb / "doc_meta.json").read_bytes()

    report = PageCountBackfill.run(kb)

    assert report.already == 1 and report.written == 0
    assert (kb / "doc_meta.json").read_bytes() == before
    assert read_meta(kb)[name]["bib"]["page_count"] == 3


# ------------------------------------------------------------------ I4


@pytest.mark.parametrize("same_name", [False, True], ids=["new-name", "same-name"])
@pytest.mark.parametrize("bib_step", ["disabled", "failing", "absent", "runs"])
def test_a_replacement_never_keeps_the_old_files_bib(tmp_path, monkeypatch, bib_step, same_name):
    """The old bib is a real ``status: final`` one, the new PDF is measurable."""
    base = tmp_path / "data"
    kb = base / "kb"
    old_name = "Old Synthetic Title.pdf"
    old_pdf = make_pdf(kb / "raw" / old_name, 9, text=TEXT)
    old_digest = file_digest(old_pdf)
    overrides = tmp_path / "overrides.json"
    overrides.write_text(json.dumps({old_digest: {"edition": "User Edition"}}), encoding="utf-8")
    _ingest(_job(base, old_name, old_pdf), step=_bib_step(overrides=overrides))
    old_bib = read_meta(kb)[old_name]["bib"]
    assert old_bib["status"] == "final" and old_bib["title"] == "Old Synthetic Title"
    assert old_bib["sources"]["edition"] == "user"

    new_name = old_name if same_name else "New Synthetic Title.pdf"
    staged = make_image_pdf(tmp_path / "staged" / "new.pdf", 2)
    new_pdf = kb / "raw" / new_name
    new_pdf.write_bytes(staged.read_bytes())
    job = _job(base, new_name, new_pdf, replaces=old_name, replaces_sha256=old_digest)

    write_doc_meta(job)
    if bib_step == "failing":
        monkeypatch.setattr(
            bib_mod, "_candidates", lambda _job: (_ for _ in ()).throw(RuntimeError("boom"))
        )
        with pytest.raises(RuntimeError):
            _bib_step()(job)
    elif bib_step != "absent":
        _bib_step(enabled=bib_step == "runs")(job)

    meta = read_meta(kb)
    if not same_name:
        assert old_name not in meta
    entry = meta[new_name]
    bib = entry["bib"]
    assert entry["sha256"] == file_digest(new_pdf)
    assert bib["page_count"] == 2 and bib["has_text_layer"] is False
    assert bib["edition"] == "User Edition" and bib["sources"]["edition"] == "user"
    if bib_step == "runs":
        assert bib["status"] == "final"
        assert bib["title"] == new_name.removesuffix(".pdf")
    else:
        # No generated field, status or retry state of the old file survives.
        assert set(bib) == {"edition", "sources", "page_count", "has_text_layer"}


@pytest.mark.parametrize("bib_step", ["disabled", "absent"])
def test_a_reduced_bib_without_user_fields_is_generated_later(tmp_path, bib_step):
    """With no user field left the bib is measurement-only, so the next bib step generates it."""
    base = tmp_path / "data"
    kb = base / "kb"
    old_name = "Old Synthetic Title.pdf"
    old_pdf = make_pdf(kb / "raw" / old_name, 9, text=TEXT)
    _ingest(_job(base, old_name, old_pdf))
    assert read_meta(kb)[old_name]["bib"]["status"] == "final"
    new_name = "New Synthetic Title.pdf"
    new_pdf = make_pdf(kb / "raw" / new_name, 2, text=TEXT)
    job = _job(base, new_name, new_pdf, replaces=old_name, replaces_sha256=file_digest(old_pdf))
    write_doc_meta(job)
    if bib_step == "disabled":
        _bib_step(enabled=False)(job)
    assert read_meta(kb)[new_name]["bib"] == {"page_count": 2, "has_text_layer": True}

    retry = _job(base, new_name, new_pdf)
    assert (
        bib_mod.write_bib(
            retry, lookup=bib_mod.BibLookup(cache=None), clock=SimClock(0), allow_network=False
        )
        == "final"
    )
    regenerated = read_meta(kb)[new_name]["bib"]
    assert regenerated["title"] == "New Synthetic Title"
    assert regenerated["page_count"] == 2


def test_a_changed_file_at_the_same_path_drops_the_generated_bib(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    _ingest(_job(base, name, make_pdf(kb / "raw" / name, 3, text=TEXT)))
    assert read_meta(kb)[name]["bib"]["status"] == "final"

    second = make_image_pdf(kb / "raw" / name, 2)
    write_doc_meta(_job(base, name, second))
    meta = read_meta(kb)

    assert meta[name]["bib"] == {"page_count": 2, "has_text_layer": False}
    assert meta[name]["sha256"] == file_digest(second)


# ------------------------------------------------------------------ I5


def test_publish_skips_a_record_of_another_version(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    first = make_pdf(kb / "raw" / name, 3, text=TEXT)
    old_record = _stage_d_record(name, file_digest(first), "Superseded Title")
    second = make_image_pdf(kb / "raw" / name, 2)
    write_doc_meta(_job(base, name, second))
    before = (kb / "doc_meta.json").read_bytes()

    report = publish(base, {("kb", _document_id(base, name)): old_record})

    assert report["stale_source"] == 1 and report["written"] == 0
    assert (kb / "doc_meta.json").read_bytes() == before


# ------------------------------------------------------------------ I6


def test_dry_runs_write_nothing(tmp_path, monkeypatch):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    other = make_pdf(kb / "raw" / "unmeasured.pdf", 4, text=TEXT)
    write_doc_meta(_job(base, name, pdf))
    register_library_document(kb / "metadata.json", "unmeasured.pdf")
    data = json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))
    data[_document_id(base, "unmeasured.pdf")] = {"tags": [], "path": "unmeasured.pdf"}
    (kb / "doc_meta.json").write_text(json.dumps(data), encoding="utf-8")
    metadata = json.loads((kb / "metadata.json").read_text(encoding="utf-8"))
    metadata.setdefault("file_hashes", {})["unmeasured.pdf"] = file_digest(other)
    (kb / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    patch_index(monkeypatch, None, {})
    before = _tree(base)

    report = PageCountBackfill.run(kb, dry_run=True)
    published = publish(
        base,
        {
            ("kb", _document_id(base, name)): _stage_d_record(
                name, file_digest(pdf), "Synthetic Beta"
            )
        },
        dry_run=True,
    )

    assert report.would_write == 1 and published["would_write"] == 1
    assert _tree(base) == before
