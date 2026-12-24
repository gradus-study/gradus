"""Consumer side of gradus-ocr's contracts: the vendored schemas and examples run through gradus-app's readers.

Synthetic data only (the examples are all ``SYNTH``).  Readers under test: ``ocr_incremental`` (``read_ocr_book``,
``complete_status``), the ocr_pages importer behind the cache-only OCR engines (``scripts/import_ocr_cache.py`` with
``parsing/engines/ocr_cache.py``), ``rag/book_meta.extract_candidates`` and ``scripts/migrate/build_import_manifest.py``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
import pytest

from deeptutor.services.ocr_incremental.adopt import complete_status
from deeptutor.services.ocr_incremental.engines import OVIS, read_ocr_book
from deeptutor.services.parsing.engines.factory import get_parser
from deeptutor.services.parsing.engines.ocr_cache import OvisOcrCacheParser
from deeptutor.services.rag.book_meta import extract_candidates
from scripts import import_ocr_cache as importer
from scripts.migrate import build_import_manifest as manifest_reader
from tests._support.pdf_fixtures import PDFBuilder
from tests.contracts.helpers import VENDOR_OCR, load_schema, sha256_listing

BATCH_SCHEMA = VENDOR_OCR / "ocr_serving_batch.v1.json"
JOBS_SCHEMA = VENDOR_OCR / "ocr_jobs.v1.json"
PAGES_SCHEMA = VENDOR_OCR / "ocr_pages.v2.json"
MANIFEST_SCHEMA = VENDOR_OCR / "rescan_manifest.v1.json"
EXAMPLES = VENDOR_OCR / "examples"
EXPECTED_FILES = {
    "ocr_jobs.v1.json",
    "ocr_pages.v2.json",
    "ocr_serving_batch.v1.json",
    "rescan_manifest.v1.json",
}


def _example(*parts: str) -> Any:
    return json.loads(EXAMPLES.joinpath(*parts).read_text(encoding="utf-8"))


def _write(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _pdf(path: Path, pages: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    builder = PDFBuilder()
    for _ in range(pages):
        builder.add_page(width=595, height=842)
    builder.write(path)
    return path


def _materialize(book: dict[str, Any], target: Path) -> Path:
    """What ``ocr_serving`` leaves in one book directory: ocr_pages.json, status.json (the book ``status``),
    raw/vendor/pNNNN.ovisocr3.json (the batch ``vendor_raw`` entries)."""
    _write(target / "ocr_pages.json", book["ocr_pages"])
    _write(target / "status.json", book["status"])
    for item in book["vendor_raw"]:
        _write(target / item["relpath"], item["payload"])
    return target


def _ok_book() -> dict[str, Any]:
    return copy.deepcopy(_example("ocr_serving_batch.v1", "result.ok.json")["books"][0])


# ---- the vendored copy ------------------------------------------------------------------------------------------


def test_vendored_files_match_sha256sums_and_record_a_source_commit() -> None:
    listed = sha256_listing(VENDOR_OCR)
    assert set(listed) == {p.relative_to(VENDOR_OCR).as_posix() for p in VENDOR_OCR.rglob("*.json")}
    assert EXPECTED_FILES <= set(listed)
    for name, digest in listed.items():
        assert hashlib.sha256((VENDOR_OCR / name).read_bytes()).hexdigest() == digest, name
    source = (VENDOR_OCR / "SOURCE_COMMIT").read_text(encoding="utf-8")
    assert "repo: gradus-ocr" in source
    assert len(source.split("commit: ")[1].strip()) == 40


@pytest.mark.parametrize(
    ("schema_path", "example"),
    [
        (BATCH_SCHEMA, ("ocr_serving_batch.v1", "result.ok.json")),
        (BATCH_SCHEMA, ("ocr_serving_batch.v1", "result.partial_failure.json")),
        (JOBS_SCHEMA, ("ocr_jobs.v1", "budget.ok.json")),
        (JOBS_SCHEMA, ("ocr_jobs.v1", "create.accepted.json")),
        (JOBS_SCHEMA, ("ocr_jobs.v1", "error.cost_refused.json")),
        (JOBS_SCHEMA, ("ocr_jobs.v1", "job.running.json")),
        (PAGES_SCHEMA, ("ocr_pages.v2", "document.ok.json")),
        (MANIFEST_SCHEMA, ("rescan_manifest.v1", "manifest.ok.json")),
        (MANIFEST_SCHEMA, ("rescan_manifest.v1", "manifest.legacy_owui_refs.json")),
    ],
)
def test_vendored_examples_validate_against_the_vendored_schemas(schema_path: Path, example: tuple[str, str]) -> None:
    schema = load_schema(schema_path)
    Draft202012Validator.check_schema(schema)
    assert list(Draft202012Validator(schema).iter_errors(_example(*example))) == []


def test_batch_schema_requires_failed_page_indexes() -> None:
    result = _example("ocr_serving_batch.v1", "result.ok.json")
    del result["books"][0]["status"]["failed_page_indexes"]
    assert list(Draft202012Validator(load_schema(BATCH_SCHEMA)).iter_errors(result))


# ---- ocr_incremental: read_ocr_book / complete_status -------------------------------------------------------------


def test_read_ocr_book_reads_the_batch_example(tmp_path: Path) -> None:
    book = _ok_book()
    directory = _materialize(book, tmp_path / "book")
    pages, archive, version = read_ocr_book(directory, [10, 11])
    assert version == book["ocr_pages"]["engine_version"] == "synth-1"
    assert set(pages) == {10, 11}
    assert all(outcome.status == "ok" and outcome.engine == OVIS for outcome in pages.values())
    assert set(archive) == {"raw/vendor/p0010.ovisocr3.json", "raw/vendor/p0011.ovisocr3.json"}
    assert complete_status(book["status"]) == 2


def test_read_ocr_book_marks_a_listed_failed_page_as_failed(tmp_path: Path) -> None:
    book = _ok_book()
    book["status"].update(failed_page_indexes=[1], failed_pages=1, ok_pages=1)
    pages, _archive, _version = read_ocr_book(_materialize(book, tmp_path / "book"), [0, 1])
    assert (pages[0].status, pages[1].status) == ("ok", "failed")
    assert complete_status(book["status"]) is None


@pytest.mark.parametrize("bad", ["missing", None, "0", [True], ["1"], {"0": 1}])
def test_read_ocr_book_rejects_a_missing_or_malformed_failed_page_indexes(tmp_path: Path, bad: Any) -> None:
    """A missing list is an error, not "no failed pages" (the old reader accepted failed pages as ok)."""
    book = _ok_book()
    book["status"].update(failed_page_indexes=[1], failed_pages=1, ok_pages=1)
    if bad == "missing":
        del book["status"]["failed_page_indexes"]
    else:
        book["status"]["failed_page_indexes"] = bad
    pages, archive, version = read_ocr_book(_materialize(book, tmp_path / "book"), [0, 1])
    assert (pages, archive, version) == ({}, {}, None)
    assert complete_status(book["status"]) is None


def test_complete_status_requires_the_list_even_when_the_counters_look_complete() -> None:
    status = _ok_book()["status"]
    assert complete_status(status) == 2
    del status["failed_page_indexes"]
    assert complete_status(status) is None


# ---- parse-cache import: scripts/import_ocr_cache.py + parsing/engines/ocr_cache.py ---------------------------------


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))


def test_import_ocr_cache_accepts_the_v2_document_example(tmp_path: Path, isolated_home: None) -> None:
    book = _ok_book()
    directory = _materialize(book, tmp_path / "book")
    pdf = _pdf(tmp_path / "synth.pdf", book["page_count"])
    result = importer.import_ocr_cache(pdf, directory / "ocr_pages.json", tmp_path / "cache", signature="synth-sig")
    assert result["status"] == "imported"
    manifest = json.loads((Path(result["cache_dir"]) / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["engine"] == "ovisocr" and manifest["engine_version"] == "synth-1"
    assert manifest["page_count"] == book["page_count"] == 2


def test_import_ocr_cache_rejects_a_document_the_schema_would_not_accept(tmp_path: Path, isolated_home: None) -> None:
    book = _ok_book()
    directory = _materialize(book, tmp_path / "book")
    pdf = _pdf(tmp_path / "synth.pdf", book["page_count"])
    document = copy.deepcopy(book["ocr_pages"])
    document["pages"][0]["elements"][0]["bbox"] = [0, 0, 5000, 10]  # outside 0..1000
    assert list(Draft202012Validator(load_schema(PAGES_SCHEMA)).iter_errors(document))
    broken = _write(directory / "broken.json", document)
    result = importer.import_ocr_cache(pdf, broken, tmp_path / "cache", signature="synth-sig")
    assert result["status"] == "failed" and result["reason"] in {"invalid_ocr_pages", "consistency_gate"}


def test_cache_only_engines_cover_the_document_engine_of_the_example() -> None:
    engine = _example("ocr_pages.v2", "document.ok.json")["engine"]
    parser = get_parser(engine)
    assert isinstance(parser, OvisOcrCacheParser) and parser.cache_only
    assert parser.signature(parser.resolve_config()).engine == engine


# ---- rag/book_meta -----------------------------------------------------------------------------------------------


def test_book_meta_reads_element_content_of_the_example_pages() -> None:
    document = _example("ocr_pages.v2", "document.ok.json")
    pages = [page["elements"] for page in document["pages"]]
    out = extract_candidates(kind="book", raw_name="synth-book.pdf", ocr_pages=pages)
    assert isinstance(out["candidates"], dict)
    # a page record that is not a list of element objects must not crash the reader either
    extract_candidates(kind="book", raw_name="synth-book.pdf", ocr_pages=[[{"category": "text"}, "junk"]])


# ---- scripts/migrate/build_import_manifest.py --------------------------------------------------------------------


def _manifest_setup(tmp_path: Path, name: str) -> tuple[Path, Path, Path, dict[str, Any]]:
    manifest = _example("rescan_manifest.v1", name)
    pdf = _pdf(tmp_path / "src" / "books" / "synth-book-a.pdf", 2)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    manifest["entries"][0]["sha256"] = digest  # entry 0 is pdf_full_ocr: point it at the real synthetic PDF
    work = tmp_path / "work"
    _write(work / digest[:16] / "ocr_pages.json", _example("ocr_pages.v2", "document.ok.json"))
    path = _write(tmp_path / "rescan_manifest.json", manifest)
    return work, path, tmp_path / "src", manifest


@pytest.mark.parametrize("name", ["manifest.ok.json", "manifest.legacy_owui_refs.json"])
def test_build_import_manifest_reads_the_rescan_manifest_examples(tmp_path: Path, name: str) -> None:
    work, path, source_root, manifest = _manifest_setup(tmp_path, name)
    entries, skipped = manifest_reader.build_report(work, path, source_root)
    assert [e["name"].split()[0] for e in entries] == [manifest["entries"][0]["sha256"][:16]]
    reasons = {s["name"].split()[0]: s["reason"] for s in skipped}
    for entry in manifest["entries"][1:]:
        kind = entry["kind"]
        expected = kind if kind in {"markdown", "text", "skip"} else "missing_pdf"
        if kind in {"pdf_full_ocr", "pdf_text_layer_first"}:
            expected = "no_ocr_pages"  # a PDF entry whose work directory has no ocr_pages.json
        assert reasons[entry["sha256"][:16]] == expected


def test_build_import_manifest_reports_skips_by_kind(tmp_path: Path) -> None:
    work, path, source_root, manifest = _manifest_setup(tmp_path, "manifest.ok.json")
    manifest["entries"] = manifest["entries"][:1] + [
        {**manifest["entries"][0], "sha256": c * 64, "source_path": f"x/{kind}.pdf", "kind": kind}
        for c, kind in (("1", "markdown"), ("2", "text"), ("3", "skip"))
    ]
    _write(path, manifest)
    _entries, skipped = manifest_reader.build_report(work, path, source_root)
    # the file name says pdf but the kind decides: no guess from the extension
    assert {s["name"].split()[0]: s["reason"] for s in skipped} == {
        "1" * 16: "markdown",
        "2" * 16: "text",
        "3" * 16: "skip",
    }


def test_build_import_manifest_reports_a_pdf_kind_with_a_non_pdf_path(tmp_path: Path) -> None:
    work, path, source_root, manifest = _manifest_setup(tmp_path, "manifest.ok.json")
    manifest["entries"][0]["source_path"] = "books/synth-book-a.txt"
    _write(path, manifest)
    _entries, skipped = manifest_reader.build_report(work, path, source_root)
    assert skipped[0]["reason"] == "not_pdf"


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.pop("schema"),
        lambda m: m.update(schema="ocr_pages"),
        lambda m: m.pop("version"),
        lambda m: m.update(version=2),
        lambda m: m.update(version=True),
        lambda m: m["entries"][0].pop("kind"),
        lambda m: m["entries"][0].update(kind="pdf_vision_magic"),
        lambda m: m.update(entries="nope"),
    ],
)
def test_build_import_manifest_rejects_a_document_that_is_not_the_contract(tmp_path: Path, change: Any) -> None:
    work, path, source_root, manifest = _manifest_setup(tmp_path, "manifest.ok.json")
    change(manifest)
    _write(path, manifest)
    with pytest.raises(ValueError):
        manifest_reader.build_report(work, path, source_root)


def test_build_import_manifest_rejects_a_bare_entry_list(tmp_path: Path) -> None:
    work, path, source_root, manifest = _manifest_setup(tmp_path, "manifest.ok.json")
    _write(path, manifest["entries"])
    with pytest.raises(ValueError):
        manifest_reader.build_report(work, path, source_root)
