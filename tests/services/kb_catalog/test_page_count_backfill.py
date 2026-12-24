"""Page-count backfill, priority, writes and ingest publication."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path

from PIL import Image
import pytest

from deeptutor.services.kb_catalog.page_count_backfill import (
    SOURCE_INDEX,
    SOURCE_PARSE_CACHE,
    SOURCE_PDF,
    PageCountBackfill,
)
from deeptutor.services.rag.doc_meta_page_count import (
    TEXT_LAYER_SCAN_BYTES_PER_PAGE,
    DocMetaPageCount,
    IndexPageCounts,
    PdfFacts,
)

PARSE_SIG = "b824bca31da7ef16"
DIGEST = hashlib.sha256(b"synthetic source bytes").hexdigest()
CURRENT_DIGEST = hashlib.sha256(b"synthetic current source bytes").hexdigest()
SUPERSEDED_DIGEST = hashlib.sha256(b"synthetic superseded source bytes").hexdigest()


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
    """A PDF whose pages hold only a noisy image, so it has no text layer."""
    import random

    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = 300, 400
    rng = random.Random(7)
    image = Image.frombytes("RGB", (width, height), bytes(
        rng.randrange(256) for _ in range(width * height * 3)
    ))
    png = BytesIO()
    image.save(png, format="PNG")
    doc = PDFBuilder()
    for _ in range(pages):
        doc.add_page(width=width, height=height).image(
            (0, 0, width, height), stream=png.getvalue()
        )
    doc.write(path)
    return path


def make_sparse_text_pdf(path: Path, *, pages: int = 10, sampled_figure: float = 0.0) -> Path:
    """A big PDF whose sampled pages hold no text; only the unsampled ones do.

    Every unsampled page carries a noisy full-page image (and its text), so the
    file is well over the scan byte threshold per page while the five pages the
    text-layer sampler reads are empty or hold an inset figure only.
    """
    import random

    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    width, height = 300, 400
    rng = random.Random(11)
    image = Image.frombytes("RGB", (width, height), bytes(
        rng.randrange(256) for _ in range(width * height * 3)
    ))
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
        page.text((72, 72), "Synthetic text layer " * 4)
        page.image((0, 0, width, height), stream=png)
    doc.write(path)
    return path


def file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_kb(tmp_path: Path, *, entries: dict[str, dict] | None = None) -> tuple[Path, Path]:
    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    (kb / "metadata.json").write_text("{}", encoding="utf-8")
    (kb / "doc_meta.json").write_text(
        json.dumps(entries or {}, ensure_ascii=False), encoding="utf-8"
    )
    return base, kb


def write_index(
    kb: Path,
    *,
    page_counts: dict[str, int] | None = None,
    signatures: dict[str, dict[str, str]] | None = None,
    digest: str = DIGEST,
) -> Path:
    version = kb / "version-1"
    version.mkdir()
    if page_counts is not None:
        pages = [
            {
                "document_key": key,
                "source_digest": digest,
                "page_index": 0,
                "page_count": count,
            }
            for key, count in page_counts.items()
        ]
        (version / "source_pages.json").write_text(
            json.dumps({"schema_version": 1, "pages": pages}), encoding="utf-8"
        )
    if signatures is not None:
        (version / "parse_signatures.json").write_text(
            json.dumps({"version": 1, "documents": signatures}), encoding="utf-8"
        )
    return version


def signature(key: str) -> dict[str, str]:
    return {
        "source_digest": DIGEST,
        "engine": "ovisocr",
        "parser_signature": PARSE_SIG,
    }


def write_published_index(
    kb: Path, *, last_pages: dict[str, int], journal_mode: str = "DELETE"
) -> Path:
    """A published tm_fts index built before ``source_pages.json`` existed."""
    from deeptutor.services.rag.pipelines.tm_fts import storage

    version = kb / "version-1"
    version.mkdir()
    connection = storage.create_database(version / "tm_fts.sqlite3")
    try:
        for key, last_page in last_pages.items():
            storage.replace_document(
                connection,
                document_key=key,
                chunks=[
                    {
                        "document_key": key,
                        "source_digest": DIGEST,
                        "file_name": key,
                        "page_index": last_page,
                        "page": last_page + 1,
                        "section": None,
                        "locator_kind": "page",
                        "content": "synthetic indexed chunk",
                    }
                ],
            )
        connection.commit()
        if journal_mode != "WAL":
            # The snapshot tests compare every file under the KB, so their
            # fixtures stay in DELETE mode; the WAL test below adds a real WAL
            # database instead of weakening those snapshots.
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.commit()
    finally:
        connection.close()
    (version / "parse_signatures.json").write_text(
        json.dumps({"version": 1, "documents": {key: signature(key) for key in last_pages}}),
        encoding="utf-8",
    )
    (version / "meta.json").write_text(
        json.dumps(
            {
                "provider": "cheap_first",
                "signature": "cheap_first",
                "state": "published",
            }
        ),
        encoding="utf-8",
    )
    return version


def write_reingested_index(kb: Path, *, superseded_last_page: int, current_last_page: int) -> Path:
    """A published index still holding the superseded digest's chunks beside the current ones."""
    from deeptutor.services.rag.pipelines.tm_fts import storage

    version = kb / "version-1"
    version.mkdir()
    connection = storage.create_database(version / "tm_fts.sqlite3")
    try:
        chunks = [
            {
                "document_key": "a.pdf",
                "source_digest": digest,
                "file_name": "a.pdf",
                "page_index": last_page,
                "page": last_page + 1,
                "section": None,
                "locator_kind": "page",
                "content": "synthetic indexed chunk",
            }
            for digest, last_page in (
                (SUPERSEDED_DIGEST, superseded_last_page),
                (CURRENT_DIGEST, current_last_page),
            )
        ]
        storage.replace_document(connection, document_key="a.pdf", chunks=chunks)
        connection.commit()
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.commit()
    finally:
        connection.close()
    (version / "parse_signatures.json").write_text(
        json.dumps(
            {
                "version": 1,
                "documents": {
                    "a.pdf": {
                        "source_digest": CURRENT_DIGEST,
                        "engine": "ovisocr",
                        "parser_signature": PARSE_SIG,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (version / "meta.json").write_text(
        json.dumps(
            {
                "provider": "cheap_first",
                "signature": "cheap_first",
                "state": "published",
            }
        ),
        encoding="utf-8",
    )
    return version


def write_stale_index(
    kb: Path, *, last_page: int, record_digest: str | None
) -> tuple[Path, dict[str, dict[str, str]]]:
    """A published index whose only chunks carry the superseded digest.

    ``record_digest`` names the digest in ``parse_signatures.json``; ``None``
    leaves the key out, so only the recorded file hash identifies the current
    version.
    """
    from deeptutor.services.rag.pipelines.tm_fts import storage

    version = kb / "version-1"
    version.mkdir()
    connection = storage.create_database(version / "tm_fts.sqlite3")
    try:
        storage.replace_document(
            connection,
            document_key="a.pdf",
            chunks=[
                {
                    "document_key": "a.pdf",
                    "source_digest": SUPERSEDED_DIGEST,
                    "file_name": "a.pdf",
                    "page_index": last_page,
                    "page": last_page + 1,
                    "section": None,
                    "locator_kind": "page",
                    "content": "synthetic superseded chunk",
                }
            ],
        )
        connection.commit()
        connection.execute("PRAGMA journal_mode=DELETE")
        connection.commit()
    finally:
        connection.close()
    records = (
        {}
        if record_digest is None
        else {
            "a.pdf": {
                "source_digest": record_digest,
                "engine": "ovisocr",
                "parser_signature": PARSE_SIG,
            }
        }
    )
    (version / "parse_signatures.json").write_text(
        json.dumps({"version": 1, "documents": records}), encoding="utf-8"
    )
    (version / "meta.json").write_text(
        json.dumps(
            {
                "provider": "cheap_first",
                "signature": "cheap_first",
                "state": "published",
            }
        ),
        encoding="utf-8",
    )
    return version, records


def snapshot_files(root: Path) -> dict[str, tuple[int, int]]:
    """Every file under *root* with its mtime and size, so a write cannot hide."""
    return {
        str(path.relative_to(root)): (path.stat().st_mtime_ns, path.stat().st_size)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def write_cache(cache_root: Path, pages: int) -> Path:
    artifact = cache_root / "tm_blocks" / DIGEST / PARSE_SIG / "ovisocr@3.json"
    artifact.parent.mkdir(parents=True)
    artifact.write_text(
        json.dumps(
            {
                "schema": "tm_blocks",
                "version": 2,
                "page_count": pages,
                "pages": [{"page_index": index} for index in range(pages)],
            }
        ),
        encoding="utf-8",
    )
    return artifact


def read_meta(kb: Path) -> dict:
    return json.loads((kb / "doc_meta.json").read_text(encoding="utf-8"))


def patch_index(monkeypatch, version: Path | None, sigs: dict[str, dict[str, str]]):
    monkeypatch.setattr(
        PageCountBackfill,
        "_index_signatures",
        classmethod(lambda cls, kb_dir, **_kwargs: (version, sigs)),
    )


def test_parse_cache_is_the_first_source(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "a.pdf", 5)
    write_cache(base.parent / "parse_cache", 7)
    version = write_index(kb, page_counts={"a.pdf": 7}, signatures={"a.pdf": signature("a.pdf")})
    patch_index(monkeypatch, version, {"a.pdf": signature("a.pdf")})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 7
    assert report.source_counts[SOURCE_PARSE_CACHE] == 1
    assert report.source_counts[SOURCE_INDEX] == 0
    assert report.missing == []


def test_index_is_used_without_a_parse_cache(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "b.pdf", 8)
    version = write_index(kb, page_counts={"b.pdf": 9}, signatures={"b.pdf": signature("b.pdf")})
    patch_index(monkeypatch, version, {"b.pdf": signature("b.pdf")})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["b.pdf"]["bib"]["page_count"] == 9
    assert report.source_counts[SOURCE_INDEX] == 1
    assert report.source_counts[SOURCE_PARSE_CACHE] == 0


def test_pdf_is_the_last_source(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "c.pdf", 4)
    patch_index(monkeypatch, None, {})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["c.pdf"]["bib"]["page_count"] == 4
    assert report.source_counts[SOURCE_PDF] == 1


def test_existing_positive_value_is_untouched(tmp_path, monkeypatch):
    base, kb = make_kb(
        tmp_path,
        entries={"a.pdf": {"tags": ["keep"], "bib": {"title": "Keep", "page_count": 12}}},
    )
    make_pdf(kb / "raw" / "a.pdf", 5)
    patch_index(monkeypatch, None, {})

    report = PageCountBackfill.run(kb)

    entry = read_meta(kb)["a.pdf"]
    assert entry["bib"] == {"title": "Keep", "page_count": 12}
    assert entry["tags"] == ["keep"]
    assert report.already == 1 and report.written == 0
    assert report.backup is None


@pytest.mark.parametrize("invalid", [0, -3, "7"])
def test_invalid_values_are_replaced(tmp_path, monkeypatch, invalid):
    base, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {
                "tags": ["keep"],
                "source_kind": "textbook",
                "bib": {"title": "Keep", "page_count": invalid},
            }
        },
    )
    make_pdf(kb / "raw" / "a.pdf", 6)
    patch_index(monkeypatch, None, {})

    PageCountBackfill.run(kb)

    entry = read_meta(kb)["a.pdf"]
    assert entry["bib"] == {"title": "Keep", "page_count": 6}
    assert entry["tags"] == ["keep"] and entry["source_kind"] == "textbook"


def test_absent_bib_is_created_with_only_the_page_count(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path, entries={"a.pdf": {"tags": ["keep"]}})
    make_pdf(kb / "raw" / "a.pdf", 3)
    patch_index(monkeypatch, None, {})

    PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"] == {
        "tags": ["keep"],
        "bib": {"page_count": 3},
    }


def test_one_timestamped_backup_before_the_first_write(tmp_path, monkeypatch):
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {"bib": {"title": "A"}},
            "b.pdf": {"bib": {"title": "B"}},
        },
    )
    make_pdf(kb / "raw" / "a.pdf", 3)
    make_pdf(kb / "raw" / "b.pdf", 4)
    patch_index(monkeypatch, None, {})
    original = (kb / "doc_meta.json").read_bytes()

    report = PageCountBackfill.run(kb)

    backups = sorted(kb.glob("doc_meta.json.bak-page-count-*"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == original
    assert report.backup == backups[0]
    meta = read_meta(kb)
    assert meta["a.pdf"]["bib"]["page_count"] == 3
    assert meta["b.pdf"]["bib"]["page_count"] == 4


def test_dry_run_writes_nothing(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 3)
    patch_index(monkeypatch, None, {})
    original = (kb / "doc_meta.json").read_bytes()

    report = PageCountBackfill.run(kb, dry_run=True)

    assert (kb / "doc_meta.json").read_bytes() == original
    assert not list(kb.glob("doc_meta.json.bak-page-count-*"))
    assert report.would_write == 1 and report.written == 0


def test_dry_run_never_rebuilds_the_tree_catalog_of_an_old_index(tmp_path):
    """A dry run must not repair the catalog of an index that lacks source_pages.json."""
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 4)
    version = write_published_index(kb, last_pages={"a.pdf": 3})
    before = snapshot_files(kb)

    report = PageCountBackfill.run(kb, dry_run=True)

    assert snapshot_files(kb) == before
    assert not (version / "p1b11d_tree_catalog.json").exists()
    assert report.would_write == 1 and report.written == 0
    assert report.source_counts[SOURCE_INDEX] == 1


def test_write_takes_the_doc_meta_lock(tmp_path, monkeypatch):
    import deeptutor.services.rag.doc_meta_page_count as module

    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 3)
    patch_index(monkeypatch, None, {})
    calls: list[Path] = []
    real_lock = module.doc_meta_lock

    @contextmanager
    def tracking(root):
        calls.append(Path(root))
        with real_lock(root):
            yield

    monkeypatch.setattr(module, "doc_meta_lock", tracking)

    PageCountBackfill.run(kb)

    assert calls == [kb.parent]


def test_disagreement_over_one_page_is_reported_and_priority_wins(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "a.pdf", 30)
    write_cache(base.parent / "parse_cache", 10)
    version = write_index(kb, page_counts={"a.pdf": 15}, signatures={"a.pdf": signature("a.pdf")})
    patch_index(monkeypatch, version, {"a.pdf": signature("a.pdf")})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 10
    assert report.disagreements == [
        {
            "document_key": "a.pdf",
            "values": {SOURCE_PARSE_CACHE: 10, SOURCE_INDEX: 15, SOURCE_PDF: 30},
            "chosen_source": SOURCE_PARSE_CACHE,
            "chosen_count": 10,
            "spread": 20,
        }
    ]


def test_index_helper_is_reused_when_source_pages_is_absent(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "a.pdf", 3)
    version = write_index(kb, signatures={"a.pdf": signature("a.pdf")})
    patch_index(monkeypatch, version, {"a.pdf": signature("a.pdf")})
    from deeptutor.services.rag.pipelines.cheap_first.book_catalog import TreeCatalogBuilder

    monkeypatch.setattr(
        TreeCatalogBuilder,
        "document_page_count",
        classmethod(lambda cls, *args, **_kwargs: 12),
    )

    PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 12


def test_reingested_key_reads_the_current_digest_in_dry_run_and_real_run(tmp_path, monkeypatch):
    """A key with two digests must not report the superseded version's last page."""
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 9)
    version = write_reingested_index(kb, superseded_last_page=3, current_last_page=8)
    patch_index(
        monkeypatch,
        version,
        {
            "a.pdf": {
                "source_digest": CURRENT_DIGEST,
                "engine": "ovisocr",
                "parser_signature": PARSE_SIG,
            }
        },
    )

    dry = PageCountBackfill.run(kb, dry_run=True)
    real = PageCountBackfill.run(kb)

    assert real.documents[0].candidates.index == dry.documents[0].candidates.index == 9


@pytest.mark.parametrize("record_digest", [CURRENT_DIGEST, None])
def test_stale_index_chunks_are_not_a_page_count_on_the_fallback(
    tmp_path, monkeypatch, record_digest
):
    """Without ``source_pages.json`` only the current digest's chunks may count."""
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 2)
    # The recorded file hash names the current version even when the parse
    # record lacks the key.
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {"a.pdf": CURRENT_DIGEST}}), encoding="utf-8"
    )
    version, records = write_stale_index(kb, last_page=40, record_digest=record_digest)
    patch_index(monkeypatch, version, records)

    dry = PageCountBackfill.run(kb, dry_run=True)
    real = PageCountBackfill.run(kb)

    assert dry.documents[0].candidates.index is None
    assert real.documents[0].candidates.index is None
    assert dry.source_counts[SOURCE_INDEX] == 0
    assert real.source_counts[SOURCE_INDEX] == 0
    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 2


def test_matching_index_chunks_still_produce_the_last_page_candidate(tmp_path, monkeypatch):
    """The digest filter must keep the fallback for the current version's chunks."""
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 2)
    version = write_published_index(kb, last_pages={"a.pdf": 40})
    patch_index(monkeypatch, version, {"a.pdf": signature("a.pdf")})

    dry = PageCountBackfill.run(kb, dry_run=True)
    real = PageCountBackfill.run(kb)

    assert dry.documents[0].candidates.index == 41
    assert real.documents[0].candidates.index == 41


def test_dry_run_on_a_wal_index_leaves_no_sidecars(tmp_path):
    """Reading a WAL index for a dry run must not create ``-wal``/``-shm``."""
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 4)
    version = write_published_index(kb, last_pages={"a.pdf": 3}, journal_mode="WAL")
    database = version / "tm_fts.sqlite3"
    # A WAL database's header keeps write/read version 2 after the writer closes.
    assert database.read_bytes()[18:20] == b"\x02\x02"
    assert not (version / "tm_fts.sqlite3-wal").exists()
    assert not (version / "tm_fts.sqlite3-shm").exists()
    before = snapshot_files(kb)

    report = PageCountBackfill.run(kb, dry_run=True)

    assert snapshot_files(kb) == before
    assert not (version / "tm_fts.sqlite3-wal").exists()
    assert not (version / "tm_fts.sqlite3-shm").exists()
    assert report.would_write == 1 and report.written == 0


def test_non_dry_run_never_builds_catalogs_or_writes_sidecars(tmp_path):
    """The write pass may touch ``doc_meta`` only, never the index it reads."""
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"title": "A"}}})
    make_pdf(kb / "raw" / "a.pdf", 4)
    version = write_published_index(kb, last_pages={"a.pdf": 3}, journal_mode="WAL")
    database = version / "tm_fts.sqlite3"
    assert database.read_bytes()[18:20] == b"\x02\x02"

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 4
    assert report.written == 1
    assert not (version / "p1b11d_tree_catalog.json").exists()
    assert not (version / "tm_fts.sqlite3-wal").exists()
    assert not (version / "tm_fts.sqlite3-shm").exists()


def test_backfill_writes_doc_meta_once_for_a_three_file_kb(tmp_path, monkeypatch):
    """Batching keeps one locked atomic write and one backup for the whole KB."""
    _, kb = make_kb(tmp_path)
    for name, pages in (("a.pdf", 1), ("b.pdf", 2), ("c.pdf", 3)):
        make_pdf(kb / "raw" / name, pages)
    patch_index(monkeypatch, None, {})
    writes: list[Path] = []
    real_write = DocMetaPageCount._atomic_write

    def counting_write(cls, path, data):
        writes.append(Path(path))
        return real_write.__func__(cls, path, data)

    monkeypatch.setattr(DocMetaPageCount, "_atomic_write", classmethod(counting_write))

    report = PageCountBackfill.run(kb)

    assert report.written == 3
    assert writes == [kb / "doc_meta.json"]
    assert len(list(kb.glob("doc_meta.json.bak-page-count-*"))) == 1


def test_max_indexed_page_plus_one_is_the_last_index_fallback(tmp_path):
    _, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "a.pdf", 3)
    write_published_index(kb, last_pages={"a.pdf": 4})

    PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 5


def test_index_page_counts_match_the_document_digest(tmp_path):
    version = tmp_path / "version-1"
    version.mkdir()
    pages = [
        {"document_key": "a.pdf", "source_digest": "d1", "page_count": 3},
        {"document_key": "a.pdf", "source_digest": "d1", "page_count": 5},
        {"document_key": "a.pdf", "source_digest": "d2", "page_count": 9},
    ]
    (version / "source_pages.json").write_text(json.dumps({"pages": pages}), encoding="utf-8")

    counts = IndexPageCounts.of(version)

    assert counts.for_document("a.pdf", "d1") == 5
    assert counts.for_document("a.pdf", "d2") == 9
    # Without a current digest the by_key maximum cannot be proven to describe
    # this version of the file, so it is not an index candidate.
    assert counts.for_document("a.pdf") is None


def test_index_page_counts_reject_a_stale_digest(tmp_path):
    version = tmp_path / "version-1"
    version.mkdir()
    pages = [{"document_key": "a.pdf", "source_digest": "d1", "page_count": 5}]
    (version / "source_pages.json").write_text(json.dumps({"pages": pages}), encoding="utf-8")

    counts = IndexPageCounts.of(version)

    assert counts.for_document("a.pdf", "d2") is None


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


def test_non_pdf_document_gets_a_count_but_no_text_layer(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path, entries={"book.epub": {"bib": {"title": "E"}}})
    (kb / "raw" / "book.epub").write_bytes(b"synthetic epub bytes")
    version = write_index(
        kb, page_counts={"book.epub": 9}, signatures={"book.epub": signature("book.epub")}
    )
    patch_index(monkeypatch, version, {"book.epub": signature("book.epub")})

    PageCountBackfill.run(kb)

    bib = read_meta(kb)["book.epub"]["bib"]
    assert bib == {"title": "E", "page_count": 9}
    assert "has_text_layer" not in bib


def test_nested_document_with_changed_content_gets_no_stale_index_candidate(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "sub" / "book.pdf", 4)
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {"sub/book.pdf": CURRENT_DIGEST}}), encoding="utf-8"
    )
    version = write_index(kb, page_counts={"sub/book.pdf": 99}, digest=SUPERSEDED_DIGEST)
    patch_index(monkeypatch, version, {})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["sub/book.pdf"]["bib"]["page_count"] == 4
    assert report.source_counts[SOURCE_INDEX] == 0
    assert report.source_counts[SOURCE_PDF] == 1


def test_nested_document_with_a_matching_digest_uses_its_own_index_count(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "sub" / "book.pdf", 4)
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {"sub/book.pdf": CURRENT_DIGEST}}), encoding="utf-8"
    )
    version = kb / "version-1"
    version.mkdir()
    (version / "source_pages.json").write_text(
        json.dumps(
            {
                "pages": [
                    {
                        "document_key": "sub/book.pdf",
                        "source_digest": CURRENT_DIGEST,
                        "page_count": 5,
                    },
                    {
                        "document_key": "sub/book.pdf",
                        "source_digest": SUPERSEDED_DIGEST,
                        "page_count": 9,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    patch_index(monkeypatch, version, {})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["sub/book.pdf"]["bib"]["page_count"] == 5
    assert report.source_counts[SOURCE_INDEX] == 1


def test_index_count_with_a_stale_digest_falls_through_to_the_pdf(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "a.pdf", 4)
    version = write_index(
        kb,
        page_counts={"a.pdf": 99},
        signatures={"a.pdf": signature("a.pdf")},
        digest="stale-digest",
    )
    patch_index(monkeypatch, version, {"a.pdf": signature("a.pdf")})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 4
    assert report.source_counts[SOURCE_INDEX] == 0
    assert report.source_counts[SOURCE_PDF] == 1


def test_default_cache_root_is_beside_knowledge_bases(tmp_path, monkeypatch):
    base, kb = make_kb(tmp_path)
    make_pdf(kb / "raw" / "a.pdf", 5)
    write_cache(base.parent / "parse_cache", 7)
    version = write_index(kb, page_counts={"a.pdf": 7}, signatures={"a.pdf": signature("a.pdf")})
    patch_index(monkeypatch, version, {"a.pdf": signature("a.pdf")})

    assert PageCountBackfill.default_cache_root(kb) == base.parent / "parse_cache"
    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 7
    assert report.source_counts[SOURCE_PARSE_CACHE] == 1


def test_kb_without_doc_meta_writes_without_a_backup(tmp_path, monkeypatch):
    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    make_pdf(kb / "raw" / "a.pdf", 3)
    patch_index(monkeypatch, None, {})

    report = PageCountBackfill.run(kb)

    assert report.writer is not None
    assert report.writer.created == 1 and report.written == 1
    assert report.backup is None
    assert read_meta(kb)["a.pdf"]["bib"]["page_count"] == 3
    assert not list(kb.glob("doc_meta.json.bak-page-count-*"))


def test_pdf_facts_detect_text_and_image_only(tmp_path):
    text_pdf = make_pdf(tmp_path / "text.pdf", 2, text="Synthetic text layer " * 4)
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

    def broken_text(*_args, **_kwargs):
        raise RuntimeError("synthetic unreadable page")

    monkeypatch.setattr(
        pdf_backend,
        "pdf_facts",
        lambda _path, _positions: (_ for _ in ()).throw(RuntimeError("sampling failed")),
    )
    monkeypatch.setattr(pdf_backend, "page_count", lambda *_args: 7)

    assert DocMetaPageCount.pdf_facts(pdf) == PdfFacts(page_count=7)


def test_backfill_records_text_layer_for_pdfs_only(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path, entries={"notes.md": {"tags": []}})
    make_pdf(kb / "raw" / "text.pdf", 2, text="Synthetic text layer " * 4)
    make_image_pdf(kb / "raw" / "scan.pdf")
    (kb / "raw" / "notes.md").write_text("Synthetic note\n", encoding="utf-8")
    patch_index(monkeypatch, None, {})

    report = PageCountBackfill.run(kb)

    meta = read_meta(kb)
    assert meta["text.pdf"]["bib"]["page_count"] == 2
    assert meta["text.pdf"]["bib"]["has_text_layer"] is True
    assert meta["scan.pdf"]["bib"]["page_count"] == 1
    assert meta["scan.pdf"]["bib"]["has_text_layer"] is False
    assert "has_text_layer" not in meta["notes.md"].get("bib", {})
    assert report.text_layer_written == 2


def test_backfill_adds_the_text_layer_to_an_existing_count(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path, entries={"a.pdf": {"bib": {"page_count": 2}}})
    make_pdf(kb / "raw" / "a.pdf", 2, text="Synthetic text layer " * 4)
    patch_index(monkeypatch, None, {})

    report = PageCountBackfill.run(kb)

    assert read_meta(kb)["a.pdf"]["bib"] == {"page_count": 2, "has_text_layer": True}
    assert report.text_layer_written == 1
    assert report.backup is not None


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
        {"a.pdf": 3},
        text_layers={"a.pdf": measured},
        digests={"a.pdf": CURRENT_DIGEST},
    )

    assert result.written == 1
    assert result.text_layer_written == 1
    entry = read_meta(kb)["a.pdf"]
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
        {"a.pdf": 3},
        text_layers={"a.pdf": False},
        digests={"a.pdf": DIGEST},
    )

    assert result.already == 1
    assert result.text_layer_written == 0
    entry = read_meta(kb)["a.pdf"]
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
        {"a.pdf": 3},
        text_layers={"a.pdf": True},
        digests={"a.pdf": DIGEST},
    )

    assert result.already == 1
    assert result.digest_recorded == 1
    entry = read_meta(kb)["a.pdf"]
    assert entry["bib"] == {"page_count": 3, "has_text_layer": True}
    assert entry["sha256"] == DIGEST


@pytest.mark.parametrize(("stored", "measured"), [(True, False), (False, True)])
def test_seed_replaces_the_text_layer_when_the_digest_changed(stored, measured):
    meta = {
        "a.pdf": {
            "sha256": SUPERSEDED_DIGEST,
            "bib": {"page_count": 3, "has_text_layer": stored},
        }
    }

    changed = DocMetaPageCount.seed(
        meta,
        {"a.pdf": 3},
        text_layers={"a.pdf": measured},
        digests={"a.pdf": CURRENT_DIGEST},
    )

    assert changed == 1
    assert meta["a.pdf"]["bib"]["page_count"] == 3
    assert meta["a.pdf"]["bib"]["has_text_layer"] is measured
    assert meta["a.pdf"]["sha256"] == CURRENT_DIGEST


def test_seed_keeps_the_text_layer_for_the_same_digest():
    meta = {
        "a.pdf": {
            "sha256": DIGEST,
            "bib": {"page_count": 3, "has_text_layer": True},
        }
    }

    changed = DocMetaPageCount.seed(
        meta,
        {"a.pdf": 3},
        text_layers={"a.pdf": False},
        digests={"a.pdf": DIGEST},
    )

    assert changed == 0
    assert meta["a.pdf"]["bib"]["has_text_layer"] is True
    assert meta["a.pdf"]["sha256"] == DIGEST


def test_seed_clears_the_text_layer_when_the_new_measurement_is_unknown():
    """A new version's unknown text layer replaces the old version's value."""
    meta = {
        "a.pdf": {
            "sha256": SUPERSEDED_DIGEST,
            "bib": {"page_count": 3, "has_text_layer": True},
        }
    }

    changed = DocMetaPageCount.seed(
        meta,
        {"a.pdf": 3},
        text_layers={"a.pdf": None},
        digests={"a.pdf": CURRENT_DIGEST},
    )

    assert changed == 1
    assert meta["a.pdf"]["bib"] == {"page_count": 3}
    assert meta["a.pdf"]["sha256"] == CURRENT_DIGEST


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
        {"a.pdf": None},
        text_layers={"a.pdf": True},
        digests={"a.pdf": CURRENT_DIGEST},
    )

    entry = read_meta(kb)["a.pdf"]
    assert result.written == 1
    assert entry["bib"] == {"has_text_layer": True}
    assert entry["sha256"] == CURRENT_DIGEST


def test_seed_with_only_a_new_digest_clears_both_old_facts():
    meta = {
        "a.pdf": {
            "sha256": SUPERSEDED_DIGEST,
            "bib": {"page_count": 3, "has_text_layer": True},
        }
    }

    changed = DocMetaPageCount.seed(meta, {}, digests={"a.pdf": CURRENT_DIGEST})

    assert changed == 1
    assert "bib" not in meta["a.pdf"]  # an emptied bib is removed
    assert meta["a.pdf"]["sha256"] == CURRENT_DIGEST


def test_seed_without_measurements_does_not_create_a_bib():
    meta = {"a.pdf": {"tags": []}}

    changed = DocMetaPageCount.seed(meta, {}, digests={"a.pdf": DIGEST})

    assert changed == 0
    assert meta["a.pdf"] == {"tags": []}


def test_backfill_records_the_digest_so_a_later_build_replaces_derived_facts(tmp_path, monkeypatch):
    _, kb = make_kb(tmp_path)
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {"book.pdf": DIGEST}}), encoding="utf-8"
    )
    make_pdf(kb / "raw" / "book.pdf", 3, text="Synthetic text layer " * 4)
    patch_index(monkeypatch, None, {})

    PageCountBackfill.run(kb)

    entry = read_meta(kb)["book.pdf"]
    assert entry["sha256"] == DIGEST
    assert "sha256" not in entry["bib"]
    assert entry["bib"]["has_text_layer"] is True

    # The same path now holds different content. ``build_kbs`` seeds through
    # ``DocMetaPageCount.seed`` with the plan's new digest.
    meta = read_meta(kb)
    changed = DocMetaPageCount.seed(
        meta,
        {"book.pdf": 5},
        text_layers={"book.pdf": False},
        digests={"book.pdf": CURRENT_DIGEST},
    )

    assert changed == 1
    assert meta["book.pdf"]["bib"]["page_count"] == 5
    assert meta["book.pdf"]["bib"]["has_text_layer"] is False


def test_backfill_replaces_both_facts_when_the_recorded_digest_changed(tmp_path, monkeypatch):
    _, kb = make_kb(
        tmp_path,
        entries={
            "a.pdf": {
                "bib": {
                    "sha256": SUPERSEDED_DIGEST,
                    "page_count": 9,
                    "has_text_layer": True,
                }
            }
        },
    )
    current = file_digest(make_image_pdf(kb / "raw" / "a.pdf", 2))
    (kb / "metadata.json").write_text(
        json.dumps({"file_hashes": {"a.pdf": current}}), encoding="utf-8"
    )
    patch_index(monkeypatch, None, {})

    report = PageCountBackfill.run(kb)

    entry = read_meta(kb)["a.pdf"]
    bib = entry["bib"]
    assert bib["page_count"] == 2
    assert bib["has_text_layer"] is False
    assert "sha256" not in bib
    assert entry["sha256"] == current
    assert report.already == 0 and report.written == 1


def test_bootstrap_page_count_failure_does_not_fail_the_bootstrap(monkeypatch, tmp_path):
    import asyncio

    from deeptutor.knowledge import add_documents as add_module

    raw_dir = tmp_path / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    indexed = raw_dir / "book.pdf"
    indexed.write_bytes(b"%PDF-1.4 synthetic")

    class PartialIndexService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **kwargs) -> bool:
            kwargs["indexed_file_callback"]([str(indexed)])
            return True

        def _resolve_provider(self, _name: str) -> str:
            return "cheap_first"

    def fail(*_args, **_kwargs):
        raise OSError("doc_meta is read-only")

    monkeypatch.setattr(add_module, "RAGService", PartialIndexService)
    monkeypatch.setattr(
        add_module.DocMetaPageCount,
        "pdf_facts",
        classmethod(lambda cls, path: PdfFacts(page_count=3, has_text_layer=True)),
    )
    monkeypatch.setattr(add_module.DocMetaPageCount, "record", classmethod(fail))

    statuses: list[dict] = []
    manager = type(
        "Manager", (), {"update_kb_status": lambda _self, **kwargs: statuses.append(kwargs)}
    )()

    count = asyncio.run(
        add_module._bootstrap_index_from_files("kb", [str(indexed)], str(tmp_path), manager)
    )

    assert count == 1
    assert statuses[-1]["progress"]["indexed_count"] == 1
    assert not (tmp_path / "kb" / "doc_meta.json").exists()


def test_bootstrap_measures_page_facts_off_the_event_loop(monkeypatch, tmp_path):
    import asyncio
    import threading
    import time

    from deeptutor.knowledge import add_documents as add_module

    raw_dir = tmp_path / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    indexed = raw_dir / "book.pdf"
    indexed.write_bytes(b"%PDF-1.4 synthetic")

    class PartialIndexService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **kwargs) -> bool:
            kwargs["indexed_file_callback"]([str(indexed)])
            return True

        def _resolve_provider(self, _name: str) -> str:
            return "cheap_first"

    progress = {"ticks": 0}
    seen: dict[str, object] = {}

    def slow_pdf_facts(_path):
        # A reader on another thread must keep the loop ticking meanwhile.
        seen["thread"] = threading.get_ident()
        before = progress["ticks"]
        deadline = time.monotonic() + 2
        while progress["ticks"] < before + 3 and time.monotonic() < deadline:
            time.sleep(0.005)
        seen["ticks_while_measuring"] = progress["ticks"] - before
        return PdfFacts(page_count=1, has_text_layer=True)

    monkeypatch.setattr(add_module, "RAGService", PartialIndexService)
    monkeypatch.setattr(
        add_module.DocMetaPageCount,
        "pdf_facts",
        classmethod(lambda cls, path: slow_pdf_facts(path)),
    )
    statuses: list[dict] = []
    manager = type(
        "Manager", (), {"update_kb_status": lambda _self, **kwargs: statuses.append(kwargs)}
    )()

    async def main() -> None:
        stop = asyncio.Event()

        async def ticker() -> None:
            while not stop.is_set():
                progress["ticks"] += 1
                await asyncio.sleep(0.005)

        task = asyncio.create_task(ticker())
        await asyncio.sleep(0)  # let the ticker arm its first timer
        try:
            await add_module._bootstrap_index_from_files(
                "kb", [str(indexed)], str(tmp_path), manager
            )
        finally:
            stop.set()
            await task

    runner = threading.get_ident()
    asyncio.run(main())

    assert seen["thread"] != runner
    assert seen["ticks_while_measuring"] >= 3
    assert statuses[-1]["progress"]["indexed_count"] == 1


def test_incremental_ingest_writes_page_count(tmp_path):
    from deeptutor.services.ocr_incremental.ingest import IngestJob, write_doc_meta

    base = tmp_path / "data"
    kb = base / "kb"
    pdf = make_pdf(kb / "raw" / "book.pdf", 6, text="Synthetic text layer " * 4)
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

    bib = read_meta(kb)["book.pdf"]["bib"]
    assert bib["page_count"] == 6
    assert bib["has_text_layer"] is True


def test_ingest_replaces_the_page_count_when_the_same_path_content_changed(tmp_path):
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    pdf = make_pdf(kb / "raw" / "book.pdf", 3, text="Synthetic text layer " * 4)
    job = _ingest_job(base, "book.pdf", pdf, sha256="2" * 64)

    write_doc_meta(job)

    entry = read_meta(kb)["book.pdf"]
    # The old content's generated title and status go with its facts.
    assert entry["bib"] == {"page_count": 3, "has_text_layer": True}
    assert entry["sha256"] == "2" * 64


def test_ingest_keeps_the_page_count_for_the_same_digest(tmp_path):
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    pdf = make_pdf(kb / "raw" / "book.pdf", 3, text="Synthetic text layer " * 4)
    job = _ingest_job(base, "book.pdf", pdf, sha256="2" * 64)

    write_doc_meta(job)

    entry = read_meta(kb)["book.pdf"]
    assert entry["bib"]["page_count"] == 99
    assert "sha256" not in entry["bib"]
    assert entry["sha256"] == "2" * 64


def test_ingest_digest_survives_the_bib_rebuild_and_invalidates_old_facts(tmp_path, monkeypatch):
    """The digest the seed wrote must outlive the bib rebuild it triggers.

    Otherwise a later same-path content change can never prove the stored
    measurements are stale, and the old page count sticks forever.
    """
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

    base = tmp_path / "data"
    kb = base / "kb"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text="Synthetic text layer " * 4)
    first = file_digest(pdf)
    job = _ingest_job(base, name, pdf, sha256=first)

    write_doc_meta(job)
    seeded_entry = read_meta(kb)[name]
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
    rebuilt_entry = read_meta(kb)[name]
    bib = rebuilt_entry["bib"]
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True
    assert "sha256" not in bib
    assert rebuilt_entry["sha256"] == first

    # The same path now holds a different, image-only file. ``build_kbs``
    # republishes through ``DocMetaPageCount.seed`` with the plan's digest.
    make_image_pdf(kb / "raw" / name, pages=5)
    facts = DocMetaPageCount.pdf_facts(kb / "raw" / name)
    second = file_digest(kb / "raw" / name)
    assert second != first
    meta = read_meta(kb)
    DocMetaPageCount.seed(
        meta,
        {name: facts.page_count},
        text_layers={name: facts.has_text_layer},
        digests={name: second},
    )
    (kb / "doc_meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    final_entry = read_meta(kb)[name]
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
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text="Synthetic text layer " * 4)
    adder = DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="cheap_first")

    adder._record_page_count(pdf)

    bib = read_meta(kb)["book.pdf"]["bib"]
    assert bib["page_count"] == 5
    assert bib["has_text_layer"] is True


def test_ingest_records_the_digest_beside_facts_that_still_match(tmp_path):
    """An entry measured before digests existed gets one once the facts agree."""
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text="Synthetic text layer " * 4)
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

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="cheap_first")._record_page_count(
        pdf
    )

    entry = read_meta(kb)["book.pdf"]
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
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text="Synthetic text layer " * 4)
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
    monkeypatch.setattr(
        add_module.DocMetaPageCount,
        "pdf_facts",
        classmethod(lambda cls, path: PdfFacts(page_count=5)),
    )

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="cheap_first")._record_page_count(
        pdf
    )

    entry = read_meta(kb)["book.pdf"]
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

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="cheap_first")._record_page_count(
        pdf
    )

    entry = read_meta(kb)["book.pdf"]
    assert entry["bib"]["page_count"] == 7
    assert "has_text_layer" not in entry["bib"]
    assert entry["sha256"] == changed_digest


def test_ingest_re_measures_facts_it_cannot_attribute_to_the_current_file(tmp_path):
    """No stored digest and a disagreeing count: the count cannot be trusted."""
    from deeptutor.knowledge.add_documents import DocumentAdder

    base = tmp_path / "data" / "knowledge_bases"
    kb = base / "kb"
    (kb / "raw").mkdir(parents=True)
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text="Synthetic text layer " * 4)
    digest = file_digest(pdf)
    (kb / "doc_meta.json").write_text(
        json.dumps(
            {"book.pdf": {"bib": {"status": "final", "title": "Synthetic Title", "page_count": 99}}}
        ),
        encoding="utf-8",
    )

    DocumentAdder(kb_name="kb", base_dir=str(base), rag_provider="cheap_first")._record_page_count(
        pdf
    )

    entry = read_meta(kb)["book.pdf"]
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
    pdf = make_pdf(kb / "raw" / "book.pdf", 5, text="Synthetic text layer " * 4)

    def swapping_facts(cls, path):
        make_pdf(path, 7, text="Synthetic replacement text layer " * 4)
        return PdfFacts(page_count=7)

    monkeypatch.setattr(add_module.DocMetaPageCount, "pdf_facts", classmethod(swapping_facts))

    with caplog.at_level(logging.WARNING, logger=add_module.__name__):
        DocumentAdder(
            kb_name="kb", base_dir=str(base), rag_provider="cheap_first"
        )._record_page_count(pdf)

    assert not (kb / "doc_meta.json").exists()
    messages = [
        record.getMessage() for record in caplog.records if record.name == add_module.__name__
    ]
    assert any("Skipped 1 page-count write" in message for message in messages)
    assert all("book.pdf" not in message for message in messages)


def test_build_time_seed_only_fills_missing_counts():
    meta = {
        "a.pdf": {"bib": {"title": "A"}},
        "b.pdf": {"bib": {"title": "B", "page_count": 10}},
        "c.pdf": {"tags": []},
    }

    changed = DocMetaPageCount.seed(meta, {"a.pdf": 3, "b.pdf": 4, "c.pdf": 5})

    assert changed == 2
    assert meta["a.pdf"]["bib"] == {"title": "A", "page_count": 3}
    assert meta["b.pdf"]["bib"]["page_count"] == 10
    assert meta["c.pdf"]["bib"] == {"page_count": 5}


# ------------------------------------------------------------------ ingest / publish hand-over


def _stub_book_candidate(job):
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


def _ingest_job(base: Path, name: str, pdf: Path, *, sha256: str = "a" * 64, **extra):
    from deeptutor.services.ocr_incremental.ingest import IngestJob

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


def test_ingest_bib_generates_fields_and_keeps_measurements(tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

    base = tmp_path / "data"
    name = "Synthetic Title Alpha.pdf"
    pdf = make_pdf(base / "kb" / "raw" / name, 4, text="Synthetic text layer " * 4)
    job = _ingest_job(base, name, pdf)

    write_doc_meta(job)
    seeded_entry = read_meta(base / "kb")[name]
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
    final_entry = read_meta(base / "kb")[name]
    bib = final_entry["bib"]
    assert bib["status"] == "final"
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["page_count"] == 4
    assert bib["has_text_layer"] is True
    assert "sha256" not in bib
    assert final_entry["sha256"] == "a" * 64


def test_replacement_bib_keeps_the_fresh_measurement(tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 3, text="Synthetic text layer " * 4)
    job = _ingest_job(
        base,
        "New Title.pdf",
        pdf,
        sha256="2" * 64,
        replaces="Old Book.pdf",
        replaces_sha256="1" * 64,
    )

    write_doc_meta(job)
    seeded = read_meta(kb)["New Title.pdf"]["bib"]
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
    assert "Old Book.pdf" not in meta
    bib = meta["New Title.pdf"]["bib"]
    assert bib["title"] == "Synthetic Title Alpha"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True


def test_replacement_drops_measurements_the_new_file_could_not_provide(tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 3, text="Synthetic text layer " * 4)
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
    seeded = read_meta(kb)["New Title.pdf"]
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
    bib = read_meta(kb)["New Title.pdf"]["bib"]
    assert "page_count" not in bib
    assert "has_text_layer" not in bib


def test_replacement_keeps_a_fresh_count_but_drops_an_unknown_text_layer(tmp_path, monkeypatch):
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    seeded = read_meta(kb)["New Title.pdf"]["bib"]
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
    bib = read_meta(kb)["New Title.pdf"]["bib"]
    assert bib["page_count"] == 3
    assert "has_text_layer" not in bib


def test_duplicate_upload_still_carries_measurements(tmp_path, monkeypatch):
    """Only replacements drop a measurement; a duplicate upload keeps carrying it."""
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    pdf = make_pdf(kb / "raw" / "Book.pdf", 3, text="Synthetic text layer " * 4)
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
    bib = read_meta(kb)["Book.pdf"]["bib"]
    assert bib["page_count"] == 99
    assert bib["has_text_layer"] is False


def test_disabled_bib_on_a_replacement_keeps_the_fresh_measurement(tmp_path):
    from deeptutor.services.ocr_incremental import bib as bib_mod
    from deeptutor.services.ocr_incremental.clock import SimClock
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta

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
    pdf = make_pdf(kb / "raw" / "New Title.pdf", 2, text="Synthetic text layer " * 4)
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

    entry = read_meta(kb)["New Title.pdf"]
    assert entry["bib"] == {"page_count": 2, "has_text_layer": True}
    assert entry["sha256"] == "2" * 64


def test_publish_keeps_measurements_when_rebuilding_the_bib(tmp_path):
    from deeptutor.services.rag.book_meta_publish import publish

    root = tmp_path / "knowledge_bases"
    kb = root / "kb"
    make_pdf(kb / "raw" / "book.pdf", 3, text="Synthetic text layer " * 4)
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

    report = publish(root, {("kb", "book.pdf"): merged})

    assert report["written"] == 1
    entry = read_meta(kb)["book.pdf"]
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
    assert publish(root, {("kb", "book.pdf"): republished})["written"] == 1
    bib = read_meta(kb)["book.pdf"]["bib"]
    assert bib["title"] == "Synthetic Title Beta"
    assert bib["page_count"] == 3
    assert bib["has_text_layer"] is True


def test_publish_preserves_the_ingest_digest_beside_the_measurements(tmp_path):
    """A stage-D rebuild keeps the digest that proves which file the facts describe."""
    from deeptutor.services.ocr_incremental.ingest import write_doc_meta
    from deeptutor.services.rag.book_meta_publish import publish

    root = tmp_path / "knowledge_bases"
    kb = root / "kb"
    name = "book.pdf"
    pdf = make_pdf(kb / "raw" / name, 3, text="Synthetic text layer " * 4)
    digest = file_digest(pdf)
    write_doc_meta(_ingest_job(root, name, pdf, sha256=digest))
    seeded_entry = read_meta(kb)[name]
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

    assert publish(root, {("kb", name): merged})["written"] == 1
    entry = read_meta(kb)[name]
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
    assert publish(root, {("kb", name): republished})["written"] == 1
    entry = read_meta(kb)[name]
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


def test_tree_catalog_resolves_a_reingested_key_to_the_parse_record_digest(tmp_path):
    """Both digests' chunks under one key: the catalogue and its sections name the current one."""
    from types import SimpleNamespace

    from deeptutor.services.rag.pipelines.cheap_first.book_catalog import TreeCatalogBuilder

    _, kb = make_kb(tmp_path)
    write_reingested_index(kb, superseded_last_page=40, current_last_page=4)
    resource = SimpleNamespace(name=kb.name, base_dir=kb)

    documents, _storage, _database = TreeCatalogBuilder.build(resource)
    keyed = [item for item in documents if item.document_key == "a.pdf"]
    assert [item.source_digest for item in keyed] == [CURRENT_DIGEST]
    assert keyed[0].max_page == 4

    catalog = TreeCatalogBuilder.document_sections(resource, "a.pdf")
    assert catalog is not None
    assert catalog.document.source_digest == CURRENT_DIGEST


def test_current_documents_keep_the_first_entry_without_a_parse_record():
    from deeptutor.services.rag.pipelines.cheap_first.book_catalog import TreeCatalogBuilder

    raw = [
        {"document_key": "a.pdf", "source_digest": SUPERSEDED_DIGEST},
        {"document_key": "a.pdf", "source_digest": CURRENT_DIGEST},
    ]

    assert TreeCatalogBuilder._current_documents(raw, {}) == [raw[0]]
    assert TreeCatalogBuilder._current_documents(
        raw, {"a.pdf": {"source_digest": CURRENT_DIGEST}}
    ) == [raw[1]]
