"""Lifecycle integration tests and focused regression tests for ``doc_meta`` facts.

Covers the lifecycle invariants of ``deeptutor.services.rag.doc_meta_page_count``
end to end across metadata writers (``write_doc_meta``, ``DocumentAdder``,
``write_bib``, stage D ``publish``, and ``DocMetaPageCount.write_missing``),
along with focused regressions for PDF measurements, recorded hashes, and index
catalog lookups.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path
import socket

from PIL import Image
import pytest

from deeptutor.knowledge.document_registry import (
    document_id_for_path,
    document_registry,
    register_library_document,
)
from deeptutor.services.ocr_incremental import bib as bib_mod
from deeptutor.services.ocr_incremental.ingest import IngestJob, write_doc_meta
from deeptutor.services.rag.book_meta_publish import publish
from deeptutor.services.rag.doc_meta_page_count import (
    TEXT_LAYER_SCAN_BYTES_PER_PAGE,
    DocMetaPageCount,
    PdfFacts,
)
from deeptutor.services.rag.source_pages import parse_artifacts_dir
from tests._support.clock import SimClock

TEXT = "Synthetic text layer " * 4
DIGEST = hashlib.sha256(b"synthetic source bytes").hexdigest()
CURRENT_DIGEST = hashlib.sha256(b"synthetic current source bytes").hexdigest()
SUPERSEDED_DIGEST = hashlib.sha256(b"synthetic superseded source bytes").hexdigest()
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """Block external network access while permitting the local library-search test server."""
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if host in _LOOPBACK_HOSTS:
            return real_connect(sock, address)
        raise OSError(f"network blocked: {address!r}")

    def guarded_getaddrinfo(host, *args, **kwargs):
        if host in _LOOPBACK_HOSTS:
            return real_getaddrinfo(host, *args, **kwargs)
        raise OSError(f"network blocked: {host!r}")

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


def _synthetic_image_bytes(width: int, height: int, tag: bytes) -> bytes:
    """Deterministic incompressible RGB bytes for synthetic scan-like PDF pages."""
    total = width * height * 3
    chunks: list[bytes] = []
    produced = 0
    block = 0
    while produced < total:
        digest = hashlib.blake2b(tag + block.to_bytes(4, "big"), digest_size=64).digest()
        chunks.append(digest)
        produced += len(digest)
        block += 1
    return b"".join(chunks)[:total]


def make_pdf(path: Path, pages: int, *, text: str | None = None) -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    doc = PDFBuilder()
    for _ in range(pages):
        page = doc.add_page()
        if text:
            page.text((72, 72), text)
    doc.write(path)
    return path


def make_image_pdf(path: Path, pages: int = 1) -> Path:
    """A PDF whose pages hold only an incompressible image, so it has no text layer."""
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = 300, 400
    image = Image.frombytes("RGB", (width, height), _synthetic_image_bytes(width, height, b"scan"))
    png = BytesIO()
    image.save(png, format="PNG")
    doc = PDFBuilder()
    for _ in range(pages):
        doc.add_page(width=width, height=height).image((0, 0, width, height), stream=png.getvalue())
    doc.write(path)
    return path


def make_sparse_text_pdf(path: Path, *, pages: int = 10, sampled_figure: float = 0.0) -> Path:
    """A big PDF whose sampled pages hold no text; only the unsampled ones do.

    Every unsampled page carries a full-page incompressible image (and its text),
    so the file is well over the scan byte threshold per page while the five
    pages the text-layer sampler reads are empty or hold an inset figure only.
    """
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = 300, 400
    image = Image.frombytes(
        "RGB", (width, height), _synthetic_image_bytes(width, height, b"sparse")
    )
    png_buffer = BytesIO()
    image.save(png_buffer, format="PNG")
    png = png_buffer.getvalue()
    sampled = set(DocMetaPageCount._text_sample_positions(pages))
    doc = PDFBuilder()
    for index in range(pages):
        page = doc.add_page(width=width, height=height)
        if index in sampled:
            if sampled_figure > 0:
                page.image((0, 0, width * sampled_figure, height), stream=png)
            continue
        page.text((72, 72), TEXT)
        page.image((0, 0, width, height), stream=png)
    doc.write(path)
    return path


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_kb(tmp_path: Path, *, entries: dict[str, dict] | None = None) -> tuple[Path, Path]:
    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "metadata.json").write_text(
        json.dumps({"library_search_label": "synthetic-page-count"}),
        encoding="utf-8",
    )
    ids = {
        name: register_library_document(kb / "metadata.json", name)[1]
        for name in (entries or {})
    }
    (kb / "doc_meta.json").write_text(
        json.dumps({ids[name]: value for name, value in (entries or {}).items()}, ensure_ascii=False),
        encoding="utf-8",
    )
    return base, kb


def read_meta(kb: Path) -> dict:
    return json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))


def read_entry(kb: Path, name: str) -> dict:
    return read_meta(kb)[document_id_for_path(kb / "metadata.json", name)]


def _id(kb: Path, name: str) -> str:
    return document_id_for_path(kb / "metadata.json", name)


def _ensure_document(kb: Path, name: str) -> str:
    metadata = kb / "metadata.json"
    if not metadata.exists():
        metadata.write_text(
            json.dumps({"library_search_label": f"synthetic-{kb.name}"}),
            encoding="utf-8",
        )
    document_id = register_library_document(metadata, name)[1]
    doc_meta = kb / "doc_meta.json"
    if doc_meta.exists():
        payload = json.loads(doc_meta.read_text(encoding="utf-8"))
        if name in payload and document_id not in payload:
            payload[document_id] = payload.pop(name)
            doc_meta.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return document_id


def _write_current_parse_records(
    kb: Path,
    *,
    pages: list[dict],
    signatures: dict[str, dict[str, str]],
) -> dict[str, str]:
    ids = {
        name: register_library_document(kb / "metadata.json", name)[1]
        for name in {str(row["document_key"]) for row in pages} | set(signatures)
    }
    artifact_dir = parse_artifacts_dir(kb)
    artifact_dir.mkdir(exist_ok=True)
    (artifact_dir / "source_pages.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "pages": [{**row, "document_key": ids[str(row["document_key"])]} for row in pages],
            }
        ),
        encoding="utf-8",
    )
    (artifact_dir / "parse_signatures.json").write_text(
        json.dumps(
            {
                "version": 1,
                "documents": {ids[name]: record for name, record in signatures.items()},
            }
        ),
        encoding="utf-8",
    )
    return ids


def _job(base: Path, name: str, pdf: Path, **extra) -> IngestJob:
    kb = base / "kb"
    kb.mkdir(parents=True, exist_ok=True)
    _ensure_document(kb, name)
    if extra.get("replaces"):
        _ensure_document(kb, extra["replaces"])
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


def _ingest_job(base: Path, name: str, pdf: Path, *, sha256: str = "a" * 64, **extra) -> IngestJob:
    _ensure_document(base / "kb", name)
    if extra.get("replaces"):
        _ensure_document(base / "kb", extra["replaces"])
    ocr = base.parent / "ocr-pages.json"
    ocr.write_text(json.dumps({"pages": [{"page_index": 0, "elements": []}]}), encoding="utf-8")
    return IngestJob(
        kb_id="kb",
        kb_base=base,
        raw_name=name,
        sha256=sha256,
        source_pdf=pdf,
        ocr_pages_path=ocr,
        tags=[],
        discipline="",
        source_kind="textbook",
        upload_refs=[],
        **extra,
    )


def _stub_book_candidate(job: IngestJob) -> dict:
    """The stage A candidate an existing bib test would extract (no page measurement)."""
    return {
        "source_path": job.raw_name,
        "sha256": job.sha256,
        "kind": "book",
        "subkind": None,
        "source_kind": job.source_kind,
        "discipline": job.discipline,
        "raw_name": job.raw_name,
        "candidates": {
            "filename_title": [
                {
                    "value": "Synthetic Title Alpha",
                    "source": "filename",
                    "confidence": "low",
                }
            ]
        },
        "review": [],
        "language": "en",
    }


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
    entry = read_entry(kb, name)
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
    entry = read_entry(kb, name)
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
    assert read_entry(kb, name)["bib"]["has_text_layer"] is True

    # The same path now holds blank pages: the length is measurable, the text layer is not.
    second = make_pdf(kb / "raw" / name, 4)
    assert DocMetaPageCount.pdf_facts(second).has_text_layer is None
    write_doc_meta(_job(base, name, second))

    entry = read_entry(kb, name)
    assert entry["sha256"] == file_digest(second)
    assert entry["bib"] == {"page_count": 4}


# ------------------------------------------------------------------ I3


def test_the_same_digest_only_fills_missing_facts(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    digest = file_digest(pdf)
    write_doc_meta(_job(base, name, pdf))
    before = (kb / "doc_meta.json").read_bytes()

    result = DocMetaPageCount.write_missing(
        kb,
        {_document_id(base, name): 5},
        text_layers={_document_id(base, name): False},
        digests={_document_id(base, name): digest},
    )

    assert result.already == 1 and result.written == 0 and result.text_layer_written == 0
    assert (kb / "doc_meta.json").read_bytes() == before
    assert read_entry(kb, name)["bib"] == {"page_count": 3, "has_text_layer": True}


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
    old_bib = read_entry(kb, old_name)["bib"]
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
        with pytest.raises(RuntimeError, match="boom"):
            _bib_step()(job)
    elif bib_step != "absent":
        _bib_step(enabled=bib_step == "runs")(job)

    meta = read_meta(kb)
    if not same_name:
        assert _id(kb, old_name) not in meta
    entry = meta[_id(kb, new_name)]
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
    assert read_entry(kb, old_name)["bib"]["status"] == "final"
    new_name = "New Synthetic Title.pdf"
    new_pdf = make_pdf(kb / "raw" / new_name, 2, text=TEXT)
    job = _job(base, new_name, new_pdf, replaces=old_name, replaces_sha256=file_digest(old_pdf))
    write_doc_meta(job)
    if bib_step == "disabled":
        _bib_step(enabled=False)(job)
    assert read_entry(kb, new_name)["bib"] == {"page_count": 2, "has_text_layer": True}

    retry = _job(base, new_name, new_pdf)
    assert (
        bib_mod.write_bib(
            retry, lookup=bib_mod.BibLookup(cache=None), clock=SimClock(0), allow_network=False
        )
        == "final"
    )
    regenerated = read_entry(kb, new_name)["bib"]
    assert regenerated["title"] == "New Synthetic Title"
    assert regenerated["page_count"] == 2


def test_a_changed_file_at_the_same_path_drops_the_generated_bib(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    _ingest(_job(base, name, make_pdf(kb / "raw" / name, 3, text=TEXT)))
    assert read_entry(kb, name)["bib"]["status"] == "final"

    second = make_image_pdf(kb / "raw" / name, 2)
    write_doc_meta(_job(base, name, second))
    meta = read_meta(kb)

    assert meta[_id(kb, name)]["bib"] == {"page_count": 2, "has_text_layer": False}
    assert meta[_id(kb, name)]["sha256"] == file_digest(second)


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


def test_dry_runs_write_nothing(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    write_doc_meta(_job(base, name, pdf))
    before = _tree(base)

    published = publish(
        base,
        {
            ("kb", _document_id(base, name)): _stage_d_record(
                name, file_digest(pdf), "Synthetic Beta"
            )
        },
        dry_run=True,
    )

    assert published["would_write"] == 1
    assert _tree(base) == before


# ------------------------------------------------------------------ I8


def test_write_takes_the_doc_meta_lock(tmp_path, monkeypatch):
    import deeptutor.services.rag.doc_meta_page_count as module

    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    calls: list[Path] = []
    before_in_lock: list[dict] = []
    after_in_lock: list[dict] = []
    real_lock = module.doc_meta_lock

    @contextmanager
    def tracking(root):
        calls.append(Path(root))
        with real_lock(root):
            before_in_lock.append(read_meta(kb))
            yield
            after_in_lock.append(read_meta(kb))

    monkeypatch.setattr(module, "doc_meta_lock", tracking)

    DocMetaPageCount.write_missing(kb, {_id(kb, "a.pdf"): 3})

    assert calls == [kb.parent]
    assert before_in_lock == [{_id(kb, "a.pdf"): {"bib": {"title": "A"}}}]
    assert after_in_lock == [
        {_id(kb, "a.pdf"): {"bib": {"title": "A", "page_count": 3}}}
    ]
    assert read_entry(kb, "a.pdf")["bib"] == {"title": "A", "page_count": 3}


# ------------------------------------------------------------------ DocMetaPageCount & PDF facts


def test_pdf_facts_detect_text_and_image_only(tmp_path):
    text_pdf = make_pdf(tmp_path / "text.pdf", 2, text=TEXT)
    scan_pdf = make_image_pdf(tmp_path / "scan.pdf")

    text_facts = DocMetaPageCount.pdf_facts(text_pdf)
    scan_facts = DocMetaPageCount.pdf_facts(scan_pdf)

    assert text_facts == PdfFacts(page_count=2, has_text_layer=True)
    assert scan_facts == PdfFacts(page_count=1, has_text_layer=False)
    assert DocMetaPageCount.pdf_facts(tmp_path / "note.txt") == PdfFacts()


@pytest.mark.parametrize("sampled_figure", [0.0, 0.5])
def test_pdf_facts_needs_scan_evidence_not_only_a_big_file(tmp_path, sampled_figure):
    """Blank or inset-figure sampled pages in a big text PDF must stay unknown.

    The byte threshold alone used to label such a file ``has_text_layer=False``
    and send it to OCR even though the sampler simply missed every text page.
    """
    pdf = make_sparse_text_pdf(tmp_path / "book.pdf", sampled_figure=sampled_figure)
    assert pdf.stat().st_size / 10 >= TEXT_LAYER_SCAN_BYTES_PER_PAGE

    facts = DocMetaPageCount.pdf_facts(pdf)

    assert facts.page_count == 10
    assert facts.has_text_layer is None


def test_pdf_facts_labels_a_full_page_image_scan_without_text(tmp_path):
    scan = make_image_pdf(tmp_path / "scan.pdf", pages=6)

    facts = DocMetaPageCount.pdf_facts(scan)

    assert facts == PdfFacts(page_count=6, has_text_layer=False)


def test_pdf_facts_keep_the_page_count_when_text_sampling_fails(tmp_path, monkeypatch):
    """One unreadable page must not discard the length already measured."""
    import pikepdf

    from deeptutor.utils import pdf_backend

    pdf = tmp_path / "book.pdf"
    with pikepdf.Pdf.new() as document:
        for _ in range(3):
            document.add_blank_page()
        document.save(pdf)

    monkeypatch.setattr(
        pdf_backend,
        "pdf_facts",
        lambda _path, _positions: (_ for _ in ()).throw(RuntimeError("sampling failed")),
    )
    monkeypatch.setattr(pdf_backend, "page_count", lambda *_args: 7)

    assert DocMetaPageCount.pdf_facts(pdf) == PdfFacts(page_count=7)


@pytest.mark.parametrize(("stored", "measured"), [(True, False), (False, True)])
def test_write_missing_replaces_the_text_layer_when_the_digest_changed(tmp_path, stored, measured):
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {
                "bib": {
                    "sha256": SUPERSEDED_DIGEST,
                    "page_count": 3,
                    "has_text_layer": stored,
                }
            }
        },
    )

    result = DocMetaPageCount.write_missing(
        kb,
        {_id(kb, "a.pdf"): 3},
        text_layers={_id(kb, "a.pdf"): measured},
        digests={_id(kb, "a.pdf"): CURRENT_DIGEST},
    )

    assert result.written == 1
    assert result.text_layer_written == 1
    entry = read_entry(kb, "a.pdf")
    bib = entry["bib"]
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is measured
    assert "sha256" not in bib  # the legacy bib digest moved beside the facts
    assert entry["sha256"] == CURRENT_DIGEST


def test_write_missing_keeps_the_text_layer_for_the_same_digest(tmp_path):
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {
                "sha256": DIGEST,
                "bib": {"page_count": 3, "has_text_layer": True},
            }
        },
    )

    result = DocMetaPageCount.write_missing(
        kb,
        {_id(kb, "a.pdf"): 3},
        text_layers={_id(kb, "a.pdf"): False},
        digests={_id(kb, "a.pdf"): DIGEST},
    )

    assert result.already == 1
    assert result.text_layer_written == 0
    entry = read_entry(kb, "a.pdf")
    assert entry["bib"] == {"page_count": 3, "has_text_layer": True}
    assert entry["sha256"] == DIGEST


def test_write_missing_adds_the_digest_to_matching_facts_that_have_none(tmp_path):
    """An entry measured before digests existed still gets one when facts agree."""
    _, kb = make_kb(
        tmp_path,
        entries={"a.pdf": {"bib": {"page_count": 3, "has_text_layer": True}}},
    )

    result = DocMetaPageCount.write_missing(
        kb,
        {_id(kb, "a.pdf"): 3},
        text_layers={_id(kb, "a.pdf"): True},
        digests={_id(kb, "a.pdf"): DIGEST},
    )

    assert result.already == 1
    assert result.digest_recorded == 1
    entry = read_entry(kb, "a.pdf")
    assert entry["bib"] == {"page_count": 3, "has_text_layer": True}
    assert entry["sha256"] == DIGEST


def test_write_missing_clears_unknown_measurements_when_the_digest_changed(tmp_path):
    """Both derived facts belong to the old version; an unknown one goes absent."""
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {
                "sha256": SUPERSEDED_DIGEST,
                "bib": {"page_count": 3, "has_text_layer": True},
            }
        },
    )

    result = DocMetaPageCount.write_missing(
        kb,
        {_id(kb, "a.pdf"): None},
        text_layers={_id(kb, "a.pdf"): True},
        digests={_id(kb, "a.pdf"): CURRENT_DIGEST},
    )

    entry = read_entry(kb, "a.pdf")
    assert result.written == 1
    assert entry["bib"] == {"has_text_layer": True}
    assert entry["sha256"] == CURRENT_DIGEST


def test_write_missing_creates_one_timestamped_backup_for_a_batch(tmp_path):
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {"bib": {"title": "A"}},
            "b.pdf": {"bib": {"title": "B"}},
        },
    )
    original = (kb / "doc_meta.json").read_bytes()

    result = DocMetaPageCount.write_missing(
        kb, {_id(kb, "a.pdf"): 3, _id(kb, "b.pdf"): 4}, backup=True
    )

    backups = sorted(kb.glob("doc_meta.json.bak-page-count-*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    assert result.backup == backups[0]
    assert result.written == 2
    meta = read_meta(kb)
    assert meta[_id(kb, "a.pdf")]["bib"] == {"title": "A", "page_count": 3}
    assert meta[_id(kb, "b.pdf")]["bib"] == {"title": "B", "page_count": 4}


def test_write_missing_without_doc_meta_creates_file_without_a_backup(tmp_path):
    _, kb = make_kb(tmp_path)
    (kb / "doc_meta.json").unlink()

    result = DocMetaPageCount.write_missing(
        kb, {_ensure_document(kb, "a.pdf"): 3}, create_missing=True, backup=True
    )

    assert result.created == 1 and result.written == 1
    assert result.backup is None
    assert read_entry(kb, "a.pdf")["bib"] == {"page_count": 3}
    assert not list(kb.glob("doc_meta.json.bak-page-count-*"))


@pytest.mark.parametrize("invalid", [0, -3, "7", True])
def test_write_missing_replaces_invalid_page_counts_without_touching_other_fields(
    tmp_path, invalid
):
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {
                "tags": ["keep"],
                "source_kind": "textbook",
                "bib": {"title": "Keep", "page_count": invalid},
            }
        },
    )

    result = DocMetaPageCount.write_missing(kb, {_id(kb, "a.pdf"): 6})

    assert result.written == 1
    entry = read_entry(kb, "a.pdf")
    assert entry["bib"] == {"title": "Keep", "page_count": 6}
    assert entry["tags"] == ["keep"] and entry["source_kind"] == "textbook"


def test_write_missing_fills_missing_text_layer_without_overwriting_page_count(tmp_path):
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"page_count": 2}}})

    result = DocMetaPageCount.write_missing(
        kb, {_id(kb, "a.pdf"): 9}, text_layers={_id(kb, "a.pdf"): True}, backup=True
    )

    assert result.written == 0 and result.already == 1 and result.text_layer_written == 1
    assert result.backup is not None
    assert read_entry(kb, "a.pdf")["bib"] == {"page_count": 2, "has_text_layer": True}


# ------------------------------------------------------------------ RecordedHashes & TreeCatalogBuilder


def test_empty_parse_artifacts_do_not_require_a_library_label(tmp_path):
    from deeptutor.services.kb_catalog.books import RecordedHashes

    kb = tmp_path / "unindexed"
    kb.mkdir()
    (kb / "metadata.json").write_text("{}", encoding="utf-8")
    assert RecordedHashes.of(kb) == {}


def test_recorded_hashes_keep_nested_document_keys(tmp_path):
    from deeptutor.services.kb_catalog.books import RecordedHashes

    _, kb = make_kb(tmp_path)
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {"sub/book.pdf": CURRENT_DIGEST}}), encoding="utf-8"
    )

    assert RecordedHashes.of(kb)["sub/book.pdf"] == CURRENT_DIGEST


def test_recorded_hashes_reject_traversal_names():
    from deeptutor.services.kb_catalog.books import RecordedHashes

    assert RecordedHashes._safe_name("book.pdf") is True
    assert RecordedHashes._safe_name("folder/book.pdf") is True
    assert RecordedHashes._safe_name("..") is False
    assert RecordedHashes._safe_name("folder/../book.pdf") is False


def test_tree_catalog_resolves_a_reingested_key_to_the_parse_record_digest(
    tmp_path, library_search
):
    from types import SimpleNamespace

    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
    from tests._support.library_seed import seed_library

    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    seed_library(
        kb,
        library_search.fresh_label(),
        {
            "a.pdf": [
                {
                    "text": "synthetic superseded passage",
                    "source_digest": SUPERSEDED_DIGEST,
                    "page_index": 40,
                },
                {
                    "text": "synthetic current passage",
                    "source_digest": CURRENT_DIGEST,
                    "page_index": 4,
                },
            ]
        },
    )
    make_pdf(kb / "raw" / "a.pdf", 5)
    _write_current_parse_records(
        kb,
        pages=[],
        signatures={"a.pdf": {"source_digest": CURRENT_DIGEST}},
    )
    resource = SimpleNamespace(name=kb.name, base_dir=kb)
    document_id = next(iter(document_registry(kb / "metadata.json")))
    documents, _storage, _database = TreeCatalogBuilder.build(resource)
    keyed = [item for item in documents if item.document_key == document_id]
    assert [item.source_digest for item in keyed] == [CURRENT_DIGEST]
    assert keyed[0].max_page == 4
    catalog = TreeCatalogBuilder.document_sections(resource, document_id)
    assert catalog is not None
    assert catalog.document.source_digest == CURRENT_DIGEST
    assert (
        TreeCatalogBuilder.indexed_page_count(
            resource, document_id, CURRENT_DIGEST, immutable=True
        )
        == 5
    )


def test_current_documents_keep_the_first_entry_without_a_parse_record():
    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    raw = [
        {"document_key": "a.pdf", "source_digest": SUPERSEDED_DIGEST},
        {"document_key": "a.pdf", "source_digest": CURRENT_DIGEST},
    ]

    assert TreeCatalogBuilder._current_documents(raw, {}) == [raw[0]]
    assert TreeCatalogBuilder._current_documents(
        raw, {"a.pdf": {"source_digest": CURRENT_DIGEST}}
    ) == [raw[1]]


# ------------------------------------------------------------------ ingest, DocumentAdder & publish hand-over


def test_incremental_ingest_writes_page_count(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    pdf = make_pdf(kb / "raw" / "book.pdf", 6, text=TEXT)
    _ensure_document(kb, "book.pdf")
    ocr = tmp_path / "ocr.json"
    ocr.write_text(
        json.dumps({"pages": [{"page_index": index} for index in range(6)]}),
        encoding="utf-8",
    )
    job = IngestJob(
        kb_id="kb",
        kb_base=base,
        raw_name="book.pdf",
        sha256="a" * 64,
        source_pdf=pdf,
        ocr_pages_path=ocr,
        tags=[],
        discipline="",
        source_kind="upload",
        upload_refs=[],
    )

    write_doc_meta(job)

    bib = read_entry(kb, "book.pdf")["bib"]
    assert bib["page_count"] == 6
    assert bib["has_text_layer"] is True


def test_ingest_replaces_the_page_count_when_the_same_path_content_changed(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "book.pdf": {
                    "tags": [],
                    "bib": {
                        "status": "final",
                        "title": "Synthetic Title",
                        "sha256": "1" * 64,
                        "page_count": 99,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    _ensure_document(kb, "book.pdf")
    pdf = make_pdf(kb / "raw" / "book.pdf", 3, text=TEXT)
    job = _ingest_job(base, "book.pdf", pdf, sha256="2" * 64)

    write_doc_meta(job)

    entry = read_entry(kb, "book.pdf")
    # The old content's generated title and status go with its facts.
    assert entry["bib"] == {"page_count": 3, "has_text_layer": True}
    assert entry["sha256"] == "2" * 64


def test_ingest_keeps_the_page_count_for_the_same_digest(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "book.pdf": {
                    "tags": [],
                    "bib": {
                        "status": "final",
                        "title": "Synthetic Title",
                        "sha256": "2" * 64,
                        "page_count": 99,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    pdf = make_pdf(kb / "raw" / "book.pdf", 3, text=TEXT)
    job = _ingest_job(base, "book.pdf", pdf, sha256="2" * 64)

    write_doc_meta(job)

    entry = read_entry(kb, "book.pdf")
    assert entry["bib"]["page_count"] == 99
    assert "sha256" not in entry["bib"]
    assert entry["sha256"] == "2" * 64


def test_ingest_digest_survives_the_bib_rebuild_and_invalidates_old_facts(tmp_path, monkeypatch):
    """The digest the seed wrote must outlive the bib rebuild it triggers.

    Otherwise a later same-path content change can never prove the stored
    measurements are stale, and the old page count sticks forever.
    """
    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    first = file_digest(pdf)
    job = _ingest_job(base, name, pdf, sha256=first)

    write_doc_meta(job)
    seeded_entry = read_entry(kb, name)
    seeded = seeded_entry["bib"]
    assert seeded["page_count"] == 3
    assert seeded["has_text_layer"] is True
    assert "sha256" not in seeded
    assert seeded_entry["sha256"] == first

    monkeypatch.setattr(bib_mod, "_candidates", _stub_book_candidate)
    outcome = bib_mod.write_bib(
        job,
        lookup=bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        allow_network=False,
    )
    assert outcome == "final"
    rebuilt_entry = read_entry(kb, name)
    bib = rebuilt_entry["bib"]
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True
    assert "sha256" not in bib
    assert rebuilt_entry["sha256"] == first

    # An image-only replacement must discard the previous content's generated title.
    make_image_pdf(kb / "raw" / name, pages=5)
    facts = DocMetaPageCount.pdf_facts(kb / "raw" / name)
    second = file_digest(kb / "raw" / name)
    assert second != first
    DocMetaPageCount.write_missing(
        kb,
        {_document_id(base, name): facts.page_count},
        text_layers={_document_id(base, name): facts.has_text_layer},
        digests={_document_id(base, name): second},
    )

    final_entry = read_entry(kb, name)
    rebuilt = final_entry["bib"]
    assert rebuilt["page_count"] == 5
    assert rebuilt["has_text_layer"] is False
    assert "sha256" not in rebuilt
    assert final_entry["sha256"] == second
    assert "title" not in rebuilt  # the old content's generated title does not stay


def test_document_adder_publishes_the_page_count(tmp_path):
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text=TEXT)
    _ensure_document(kb, "book.pdf")
    adder = DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="library_search")

    adder._record_page_count(pdf)

    bib = read_entry(kb, "book.pdf")["bib"]
    assert bib["page_count"] == 5
    assert bib["has_text_layer"] is True


def test_ingest_records_the_digest_beside_facts_that_still_match(tmp_path):
    """An entry measured before digests existed gets one once the facts agree."""
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text=TEXT)
    _ensure_document(kb, "book.pdf")
    digest = file_digest(pdf)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "book.pdf": {
                    "bib": {
                        "status": "final",
                        "title": "Synthetic Title",
                        "page_count": 5,
                        "has_text_layer": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _ensure_document(kb, "book.pdf")

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="library_search")._record_page_count(
        pdf
    )

    entry = read_entry(kb, "book.pdf")
    bib = entry["bib"]
    assert bib["page_count"] == 5
    assert bib["title"] == "Synthetic Title"
    assert "sha256" not in bib
    assert entry["sha256"] == digest


def test_ingest_records_the_digest_when_only_the_page_count_was_measured(tmp_path, monkeypatch):
    """An unsupplied text layer must not stop the digest from being recorded."""
    from deeptutor.knowledge import add_documents as add_module
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text=TEXT)
    _ensure_document(kb, "book.pdf")
    digest = file_digest(pdf)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "book.pdf": {
                    "bib": {
                        "status": "final",
                        "title": "Synthetic Title",
                        "page_count": 5,
                        "has_text_layer": True,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    _ensure_document(kb, "book.pdf")
    monkeypatch.setattr(
        add_module.DocMetaPageCount,
        "pdf_facts",
        classmethod(lambda cls, path: PdfFacts(page_count=5)),
    )

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="library_search")._record_page_count(
        pdf
    )

    entry = read_entry(kb, "book.pdf")
    assert entry["sha256"] == digest
    assert entry["bib"]["has_text_layer"] is True

    make_pdf(pdf, 7, text="Synthetic replacement text layer " * 4)
    changed_digest = file_digest(pdf)
    assert changed_digest != digest
    monkeypatch.setattr(
        add_module.DocMetaPageCount,
        "pdf_facts",
        classmethod(lambda cls, path: PdfFacts(page_count=7)),
    )

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="library_search")._record_page_count(
        pdf
    )

    entry = read_entry(kb, "book.pdf")
    assert entry["bib"]["page_count"] == 7
    assert "has_text_layer" not in entry["bib"]
    assert entry["sha256"] == changed_digest


def test_ingest_re_measures_facts_it_cannot_attribute_to_the_current_file(tmp_path):
    """No stored digest and a disagreeing count: the count cannot be trusted."""
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text=TEXT)
    _ensure_document(kb, "book.pdf")
    digest = file_digest(pdf)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {"book.pdf": {"bib": {"status": "final", "title": "Synthetic Title", "page_count": 99}}}
        ),
        encoding="utf-8",
    )
    _ensure_document(kb, "book.pdf")

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="library_search")._record_page_count(
        pdf
    )

    entry = read_entry(kb, "book.pdf")
    bib = entry["bib"]
    assert bib["page_count"] == 5
    assert bib["title"] == "Synthetic Title"
    assert "sha256" not in bib
    assert entry["sha256"] == digest


def test_ingest_skips_the_write_when_the_file_changes_while_measured(tmp_path, monkeypatch, caplog):
    """A measurement cannot describe a file whose bytes changed under it."""
    from deeptutor.knowledge import add_documents as add_module
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text=TEXT)
    _ensure_document(kb, "book.pdf")

    def swapping_facts(cls, path):
        make_pdf(path, 7, text="Synthetic replacement text layer " * 4)
        return PdfFacts(page_count=7)

    monkeypatch.setattr(add_module.DocMetaPageCount, "pdf_facts", classmethod(swapping_facts))

    with caplog.at_level(logging.WARNING, logger=add_module.__name__):
        DocumentAdder(
            kb_name="kb", base_dir=str(base), rag_provider="library_search"
        )._record_page_count(pdf)

    assert not (kb / "doc_meta.json").exists()
    messages = [
        record.getMessage() for record in caplog.records if record.name == add_module.__name__
    ]
    assert any("Skipped 1 page-count write" in message for message in messages)
    assert all("book.pdf" not in message for message in messages)


def test_ingest_bib_generates_fields_and_keeps_measurements(tmp_path, monkeypatch):
    base = tmp_path / "data"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(base / "kb" / "raw" / name, 4, text=TEXT)
    job = _ingest_job(base, name, pdf)

    write_doc_meta(job)
    seeded_entry = read_entry(base / "kb", name)
    assert seeded_entry["bib"] == {"page_count": 4, "has_text_layer": True}
    assert seeded_entry["sha256"] == "a" * 64

    monkeypatch.setattr(bib_mod, "_candidates", _stub_book_candidate)
    outcome = bib_mod.write_bib(
        job,
        lookup=bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        allow_network=False,
    )

    assert outcome == "final"
    final_entry = read_entry(base / "kb", name)
    bib = final_entry["bib"]
    assert bib["status"] == "final"
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["page_count"] == 4
    assert bib["has_text_layer"] is True
    assert "sha256" not in bib
    assert final_entry["sha256"] == "a" * 64


def test_replacement_bib_keeps_the_fresh_measurement(tmp_path, monkeypatch):
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "Old Book.pdf": {
                    "bib": {
                        "title": "Old Title",
                        "page_count": 99,
                        "has_text_layer": False,
                        "sources": {"title": "cip"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 3, text=TEXT)
    job = _ingest_job(
        base,
        "New Title.pdf",
        pdf,
        sha256="2" * 64,
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )

    write_doc_meta(job)
    seeded = read_entry(kb, "New Title.pdf")["bib"]
    # The replaced file's generated title is not carried, only this file's facts.
    assert seeded == {"page_count": 3, "has_text_layer": True}

    monkeypatch.setattr(bib_mod, "_candidates", _stub_book_candidate)
    outcome = bib_mod.write_bib(
        job,
        lookup=bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        allow_network=False,
    )

    assert outcome == "final"
    meta = read_meta(kb)
    assert _id(kb, "Old Book.pdf") not in meta
    bib = read_entry(kb, "New Title.pdf")["bib"]
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True


def test_replacement_drops_measurements_the_new_file_could_not_provide(tmp_path, monkeypatch):
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "Old Book.pdf": {
                    "bib": {
                        "title": "Old Title",
                        "page_count": 99,
                        "has_text_layer": False,
                        "sources": {"title": "cip"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 3, text=TEXT)
    job = _ingest_job(
        base,
        "New Title.pdf",
        pdf,
        sha256="2" * 64,
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )
    monkeypatch.setattr(
        bib_mod.DocMetaPageCount, "pdf_facts", classmethod(lambda cls, path: PdfFacts())
    )

    write_doc_meta(job)
    seeded = read_entry(kb, "New Title.pdf")
    assert "bib" not in seeded  # neither the old title nor the old facts carry
    assert seeded["sha256"] == "2" * 64

    monkeypatch.setattr(bib_mod, "_candidates", _stub_book_candidate)
    outcome = bib_mod.write_bib(
        job,
        lookup=bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        allow_network=False,
    )

    assert outcome == "final"
    bib = read_entry(kb, "New Title.pdf")["bib"]
    assert "page_count" not in bib
    assert "has_text_layer" not in bib


def test_replacement_keeps_a_fresh_count_but_drops_an_unknown_text_layer(tmp_path, monkeypatch):
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "Old Book.pdf": {
                    "bib": {
                        "title": "Old Title",
                        "page_count": 99,
                        "has_text_layer": False,
                        "sources": {"title": "cip"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    # Blank pages: the length is measurable, the text layer is not.
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 3)
    assert DocMetaPageCount.pdf_facts(pdf) == PdfFacts(page_count=3, has_text_layer=None)
    job = _ingest_job(
        base,
        "New Title.pdf",
        pdf,
        sha256="2" * 64,
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )

    write_doc_meta(job)
    seeded = read_entry(kb, "New Title.pdf")["bib"]
    assert seeded["page_count"] == 3
    assert "has_text_layer" not in seeded

    monkeypatch.setattr(bib_mod, "_candidates", _stub_book_candidate)
    outcome = bib_mod.write_bib(
        job,
        lookup=bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        allow_network=False,
    )

    assert outcome == "final"
    bib = read_entry(kb, "New Title.pdf")["bib"]
    assert bib["page_count"] == 3
    assert "has_text_layer" not in bib


def test_duplicate_upload_still_carries_measurements(tmp_path, monkeypatch):
    """Only replacements drop a measurement; a duplicate upload keeps carrying it."""
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "Book.pdf": {
                    "bib": {
                        "status": "pending",
                        "title": "Old Title",
                        "page_count": 99,
                        "has_text_layer": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    pdf = make_pdf(kb / "raw" / "Book.pdf", 3, text=TEXT)
    job = _ingest_job(base, "Book.pdf", pdf)
    monkeypatch.setattr(
        bib_mod.DocMetaPageCount, "pdf_facts", classmethod(lambda cls, path: PdfFacts())
    )

    write_doc_meta(job)
    monkeypatch.setattr(bib_mod, "_candidates", _stub_book_candidate)
    outcome = bib_mod.write_bib(
        job,
        lookup=bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        allow_network=False,
    )

    assert outcome == "final"
    bib = read_entry(kb, "Book.pdf")["bib"]
    assert bib["page_count"] == 99
    assert bib["has_text_layer"] is False


def test_disabled_bib_on_a_replacement_keeps_the_fresh_measurement(tmp_path):
    base = tmp_path / "data"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "Old Book.pdf": {
                    "bib": {"title": "Old Title", "page_count": 99, "sources": {"title": "cip"}}
                }
            }
        ),
        encoding="utf-8",
    )
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 2, text=TEXT)
    job = _ingest_job(
        base,
        "New Title.pdf",
        pdf,
        sha256="2" * 64,
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )
    write_doc_meta(job)

    step = bib_mod.make_write_bib_step(
        bib_mod.BibLookup(cache=None),
        clock=SimClock(0),
        settings=bib_mod.BibSettings(enabled=False),
    )
    step(job)

    entry = read_entry(kb, "New Title.pdf")
    assert entry["bib"] == {"page_count": 2, "has_text_layer": True}
    assert entry["sha256"] == "2" * 64


def test_publish_keeps_measurements_when_rebuilding_the_bib(tmp_path):
    root = tmp_path / "knowledge_bases"
    kb = root / "kb"
    make_pdf(kb / "raw" / "book.pdf", 3, text=TEXT)
    document_id = _ensure_document(kb, "book.pdf")
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {
                "book.pdf": {
                    "tags": ["keep"],
                    "bib": {"page_count": 3, "has_text_layer": True},
                }
            }
        ),
        encoding="utf-8",
    )
    _ensure_document(kb, "book.pdf")
    merged = {
        "source_path": "book.pdf",
        "sha256": "a" * 64,
        "kind": "book",
        "kb": "kb",
        "discipline": "",
        "display_label": "Synthetic Title",
        "fields": {
            "title": {"value": "Synthetic Title", "source": "cip", "confidence": "high"},
            "language": {"value": "en", "source": "cip", "confidence": "high"},
        },
    }

    report = publish(root, {("kb", document_id): merged})

    assert report["written"] == 1
    entry = read_entry(kb, "book.pdf")
    assert entry["tags"] == ["keep"]
    assert entry["bib"]["title"] == "Synthetic Title"
    assert entry["bib"]["page_count"] == 3
    assert entry["bib"]["has_text_layer"] is True
    assert "sha256" not in entry["bib"]
    assert "sha256" not in entry  # publish never invents a digest

    republished = {
        **merged,
        "display_label": "Synthetic Title Beta",
        "fields": {
            **merged["fields"],
            "title": {"value": "Synthetic Title Beta", "source": "cip", "confidence": "high"},
        },
    }
    assert publish(root, {("kb", document_id): republished})["written"] == 1
    bib = read_entry(kb, "book.pdf")["bib"]
    assert bib["title"] == "Synthetic Title Beta"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True


def test_publish_preserves_the_ingest_digest_beside_the_measurements(tmp_path):
    """A stage-D rebuild keeps the digest that proves which file the facts describe."""
    root = tmp_path / "knowledge_bases"
    kb = root / "kb"
    name = "book.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text=TEXT)
    digest = file_digest(pdf)
    write_doc_meta(_ingest_job(root, name, pdf, sha256=digest))
    seeded_entry = read_entry(kb, name)
    assert "sha256" not in seeded_entry["bib"]
    assert seeded_entry["sha256"] == digest

    merged = {
        "source_path": name,
        "sha256": digest,
        "kind": "book",
        "kb": "kb",
        "discipline": "",
        "display_label": "Synthetic Title",
        "fields": {
            "title": {"value": "Synthetic Title", "source": "cip", "confidence": "high"},
            "language": {"value": "en", "source": "cip", "confidence": "high"},
        },
    }

    assert publish(root, {("kb", _id(kb, name)): merged})["written"] == 1
    entry = read_entry(kb, name)
    bib = entry["bib"]
    assert bib["title"] == "Synthetic Title"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True
    assert "sha256" not in bib
    assert entry["sha256"] == digest

    republished = {
        **merged,
        "display_label": "Synthetic Title Beta",
        "fields": {
            **merged["fields"],
            "title": {"value": "Synthetic Title Beta", "source": "cip", "confidence": "high"},
        },
    }
    assert publish(root, {("kb", _id(kb, name)): republished})["written"] == 1
    entry = read_entry(kb, name)
    bib = entry["bib"]
    assert bib["title"] == "Synthetic Title Beta"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True
    assert "sha256" not in bib
    assert entry["sha256"] == digest


def test_measurement_only_bib_is_not_kept():
    from deeptutor.services.ocr_incremental.bib import _is_kept

    assert not _is_kept({"page_count": 3})
    assert not _is_kept({"page_count": 3, "has_text_layer": True})
    # The recorded digest describes the measurements, not a finished bib.
    assert not _is_kept({"page_count": 3, "has_text_layer": True, "sha256": "a" * 64})
    assert _is_kept({"title": "Synthetic Title"})
    assert _is_kept({"title": "Synthetic Title", "page_count": 3})
    assert not _is_kept({"status": "pending", "title": "Synthetic Title"})
    assert not _is_kept(None)
    assert not _is_kept({})
