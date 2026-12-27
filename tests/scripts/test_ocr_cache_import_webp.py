# MIT-licensed project file (not derived from DeepTutor sources).
"""OCR cache importer behaviour with WebP crops (synthetic data)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pikepdf
import pytest

from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.tm_blocks import OcrAdapterRegistry, TmBlocksCache
from deeptutor.services.rag.tm_blocks import ocr_adapters as oa
from deeptutor.services.rag.tm_blocks.page_text import PageTextBuilder
from scripts import import_ocr_cache as importer
from scripts.migrate import build_import_manifest as helper


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))


def _pdf(path: Path, shade: int = 0) -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    doc = PDFBuilder()
    page = doc.add_page(width=595, height=842)
    page.text((72, 100), f"synthetic {shade}")
    page.rectangle((80, 120, 280, 250), color=(1, 0, 0), fill=(0, 0, 1))
    doc.write(path)
    return path


def _payload() -> dict:
    return {
        "schema": "ocr_pages",
        "version": 1,
        "engine": "ovisocr",
        "engine_version": "t",
        "pages": [
            {
                "page_index": 0,
                "image_width": 1000,
                "image_height": 1000,
                "bbox_space": "norm1000",
                "elements": [
                    {"category": "text", "content": "SYNTH A", "bbox": [1, 1, 500, 60]},
                    {"category": "image", "content": "", "bbox": [100, 100, 500, 300]},
                    {
                        "category": "figure_title",
                        "content": "Figure 1 synth",
                        "bbox": [100, 310, 500, 340],
                    },
                    {
                        "category": "table",
                        "content": "<table><tr><td>1</td></tr></table>",
                        "bbox": [100, 400, 500, 600],
                    },
                    {
                        "category": "display_formula",
                        "content": "x^2",
                        "bbox": [100, 650, 500, 700],
                        "crop": {"bbox": [95, 645, 505, 705]},
                    },
                ],
            }
        ],
    }


def _write(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _crops(entry: Path) -> dict[str, bytes]:
    folder = entry / "tm_crops" / "ovisocr@3"
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


def test_two_imports_give_byte_identical_crops(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    first = importer.import_ocr_cache(pdf, src, tmp_path / "c1")
    second = importer.import_ocr_cache(pdf, src, tmp_path / "c2")
    crops = _crops(Path(first["cache_dir"]))
    assert len(crops) == 3 and first["tm_crop_count"] == 3
    assert crops == _crops(Path(second["cache_dir"]))


def test_manifest_records_encoder_provenance(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _payload()), tmp_path / "c")
    manifest = json.loads((Path(result["cache_dir"]) / "manifest.json").read_text("utf-8"))
    encoder = manifest["webp_encoder"]
    assert encoder["pillow"] and encoder["libwebp"] and encoder["rule"] == oa.WEBP_RULE


def test_already_exists_without_tm_blocks_converts_in_place(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    root = tmp_path / "c"
    first = importer.import_ocr_cache(pdf, src, root)
    tm_dir = root / "tm_blocks"
    for path in sorted(tm_dir.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()
    second = importer.import_ocr_cache(pdf, src, root)
    assert second["status"] == "already_exists"
    assert second["tm_blocks_count"] == first["tm_blocks_count"] > 0
    assert list(tm_dir.rglob("ovisocr@3*.json"))


def test_already_exists_with_stale_stamp_is_reconverted(tmp_path):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    root = tmp_path / "c"
    first = importer.import_ocr_cache(pdf, src, root)
    cache = TmBlocksCache(root)
    document = cache.lookup(first["source_sha256"], first["signature"], "ovisocr", "3")
    document.derivations[importer.OCR_PAGES_STAMP].version = "stale"
    cache.store(document)
    second = importer.import_ocr_cache(pdf, src, root)
    assert second["status"] == "already_exists"
    fresh = cache.lookup(first["source_sha256"], first["signature"], "ovisocr", "3")
    assert fresh.derivations[importer.OCR_PAGES_STAMP].version != "stale"


def test_failed_validation_keeps_the_old_entry_on_force(tmp_path, monkeypatch):
    pdf = _pdf(tmp_path / "a.pdf")
    src = _write(tmp_path / "o.json", _payload())
    root = tmp_path / "c"
    first = importer.import_ocr_cache(pdf, src, root)
    changed = _payload()
    changed["pages"][0]["elements"][0]["content"] = "SYNTH B"
    _write(src, changed)

    def boom(self):
        raise ValueError("invalid")

    monkeypatch.setattr(oa.TmBlocksDocument, "validate_integrity", boom, raising=False)
    result = importer.import_ocr_cache(pdf, src, root, force=True)
    assert result["status"] == "failed"
    entry = Path(first["cache_dir"])
    assert "SYNTH A" in (entry / "ocr_pages.json").read_text("utf-8")
    assert [p.name for p in entry.parent.iterdir()] == [entry.name]


def test_batch_results_identical_for_one_and_two_workers(tmp_path):
    entries = []
    for index in range(3):
        pdf = _pdf(tmp_path / f"b{index}.pdf", index)
        entries.append(
            {
                "name": f"b{index}",
                "source_pdf": str(pdf),
                "ocr_pages": str(_write(tmp_path / f"o{index}.json", _payload())),
            }
        )
    entries.append(
        {
            "name": "bad",
            "source_pdf": str(tmp_path / "none.pdf"),
            "ocr_pages": str(tmp_path / "o0.json"),
        }
    )

    def normal(report):
        return json.loads(
            json.dumps(report)
            .replace(str(tmp_path / "c1"), "ROOT")
            .replace(str(tmp_path / "c2"), "ROOT")
        )

    one = importer.run_batch(entries, cache_root=tmp_path / "c1", workers=1)
    two = importer.run_batch(entries, cache_root=tmp_path / "c2", workers=2)
    assert normal(one)["summary"] == normal(two)["summary"]
    assert (
        [b["name"] for b in one["books"]]
        == [b["name"] for b in two["books"]]
        == ["b0", "b1", "b2", "bad"]
    )
    assert [b["status"] for b in one["books"]] == [b["status"] for b in two["books"]]
    assert [b.get("tm_crop_count") for b in one["books"]] == [
        b.get("tm_crop_count") for b in two["books"]
    ]


def test_pipeline_reuses_imported_tm_blocks_and_names_visuals_after_the_kb_file(
    tmp_path, monkeypatch
):
    lib = _pdf(tmp_path / "lib" / "uuid123_Library Name (books.example.test).pdf")
    root = tmp_path / "cache"
    result = importer.import_ocr_cache(lib, _write(tmp_path / "o.json", _payload()), root)
    document = TmBlocksCache(root).lookup(
        result["source_sha256"], result["signature"], "ovisocr", "3"
    )
    assert document.source.file_name == lib.name  # the stored stamp keeps the library name
    kb = tmp_path / "kb"
    raw = kb / "raw" / "Real Book Title.pdf"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(lib.read_bytes())
    calls = []
    original = oa.StructuredOcrBlockAdapter.convert
    monkeypatch.setattr(
        oa.StructuredOcrBlockAdapter,
        "convert",
        lambda self, source: calls.append(1) or original(self, source),
    )

    class Stub:
        def active_engine(self):
            return ""

    pages = FulltextIndex(str(kb), cache_root=root, parse_service=Stub())._load_mineru_pages(
        raw, kb, "ovisocr"
    )
    assert calls == []  # tm_blocks from the import are reused, nothing is converted
    visuals = [v for page in pages for v in page.visual_blocks]
    assert visuals and {v.file_name for v in visuals} == {"Real Book Title.pdf"}
    from deeptutor.services.rag.tm_blocks.visuals import TmVisualAssetCandidateFactory

    candidate = TmVisualAssetCandidateFactory().candidate(visuals[0], kb_dir=kb)
    assert candidate.record["file_name"] == "Real Book Title.pdf"
    assert OcrAdapterRegistry.for_engine("ovisocr").version == "3"


def _rescan(tmp_path, books):
    work = tmp_path / "work"
    source_root = tmp_path / "src"
    entries = []
    for index, (rel, kind) in enumerate(books):
        path = source_root / rel
        if kind != "md":
            _pdf(path, index)
        sha = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "f" * 64
        if kind == "sha_mismatch":
            sha = "a" * 64  # the manifest claims another file than the one on disk
        if kind == "missing":
            path.unlink()
        if kind in ("ok", "sha_mismatch", "missing"):
            _write(work / sha[:16] / "ocr_pages.json", _payload())
        entries.append(
            {"sha256": sha, "source_path": rel, "kind": "markdown" if kind == "md" else "pdf_full_ocr"}
        )
    manifest = _write(
        tmp_path / "rescan.json", {"schema": "rescan_manifest", "version": 1, "entries": entries}
    )
    return work, manifest, source_root


def test_manifest_helper_reports_skips_and_cli_exit_codes(tmp_path):
    work, manifest, source_root = _rescan(
        tmp_path,
        [
            ("a.pdf", "ok"),
            ("b.pdf", "no_ocr_pages"),
            ("c.pdf", "missing"),
            ("d.pdf", "sha_mismatch"),
            ("e.md", "md"),
        ],
    )
    entries, skipped = helper.build_report(work, manifest, source_root)
    assert len(entries) == 1
    assert {s["reason"] for s in skipped} == {
        "no_ocr_pages",
        "missing_pdf",
        "sha_mismatch",
        "markdown",
    }
    out = tmp_path / "out.json"
    args = ["--work", str(work), "--manifest", str(manifest), "--out", str(out)]
    assert helper.main([*args, "--source-root", str(source_root)]) == 0
    assert len(json.loads(out.read_text("utf-8"))["skipped"]) == 4
    empty = _write(
        tmp_path / "empty.json", {"schema": "rescan_manifest", "version": 1, "entries": []}
    )
    code = helper.main(
        [
            "--work",
            str(work),
            "--manifest",
            str(empty),
            "--out",
            str(out),
            "--source-root",
            str(source_root),
        ]
    )
    assert code == 1
    with pytest.raises(SystemExit):
        helper.main(args)  # --source-root is required
    with pytest.raises(ValueError):
        helper.build_report(work, manifest, None)


def _broken_stream_pdf(path: Path) -> Path:
    from tests._support.pdf_fixtures import PDFBuilder

    path.parent.mkdir(parents=True, exist_ok=True)
    doc = PDFBuilder()
    doc.add_page(width=595, height=842).text((72, 100), "x")
    doc.write(path)
    with pikepdf.Pdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.pages[0].Contents.write(b"BT 387.73l 482.24707.73l ET\nq 1 2 foo\n")
        pdf.save(path)
    return path


def test_a_broken_stream_imports_without_engine_noise_on_stdout(tmp_path, capfd):
    """Conversion reads the PDF through pdf_backend, so no MuPDF messages arise to count."""
    pdf = _broken_stream_pdf(tmp_path / "bad.pdf")
    payload = _payload()
    payload["pages"][0]["elements"] = [
        {"category": "image", "content": "", "bbox": [100, 100, 500, 300]}
    ]
    result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", payload), tmp_path / "c")
    assert result["status"] == "imported"
    captured = capfd.readouterr()
    assert "MuPDF" not in captured.out and "MuPDF" not in captured.err


def test_batch_stdout_is_pure_json(tmp_path, capfd):
    pdf = _broken_stream_pdf(tmp_path / "bad.pdf")
    payload = _payload()
    payload["pages"][0]["elements"] = [
        {"category": "image", "content": "", "bbox": [100, 100, 500, 300]}
    ]
    batch = _write(
        tmp_path / "b.json",
        {
            "books": [
                {"source_pdf": str(pdf), "ocr_pages": str(_write(tmp_path / "o.json", payload))}
            ]
        },
    )
    assert (
        importer.main(
            ["--manifest", str(batch), "--cache-root", str(tmp_path / "c"), "--workers", "1"]
        )
        == 0
    )
    report = json.loads(capfd.readouterr().out)
    assert report["summary"]["books_ok"] == 1


def test_unreadable_page_labels_do_not_break_conversion(tmp_path):
    from deeptutor.utils import pdf_backend

    pdf = _pdf(tmp_path / "a.pdf")
    with pikepdf.Pdf.open(pdf, allow_overwriting_input=True) as document:
        document.Root.PageLabels = pikepdf.Dictionary(
            Nums=pikepdf.Array([0, pikepdf.Dictionary(S=pikepdf.Name("/InvalidStyle"))])
        )
        document.save(pdf)
    # An unsupported numbering style cannot produce a label; conversion must still succeed.
    assert pdf_backend.page_labels(pdf) == [""]
    result = importer.import_ocr_cache(pdf, _write(tmp_path / "o.json", _payload()), tmp_path / "c")
    assert result["status"] == "imported"
    document = TmBlocksCache(tmp_path / "c").lookup(
        result["source_sha256"], result["signature"], "ovisocr", "3"
    )
    assert {page.page_label for page in document.pages} == {""}
