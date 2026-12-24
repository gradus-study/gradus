# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
import pytest

from deeptutor.services.parsing import cache
from deeptutor.services.parsing.types import ParsedDocument
from deeptutor.services.rag.source_pages import build_pdf_documents
from scripts import import_mineru_cache as importer
from tests._support.pdf_fixtures import PDFBuilder


def _make_pdf(path: Path, page_count: int, marker: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = PDFBuilder()
    for page_index in range(page_count):
        document.add_page().text((72, 770), f"{marker} page {page_index + 1}")
    document.write(path)


def _make_artifact(
    root: Path,
    *,
    name: str,
    page_index: int,
    origin_pages: int | None = None,
) -> tuple[Path, Path]:
    artifact = root / "artifacts" / name
    (artifact / "images").mkdir(parents=True)
    (artifact / f"{name}.md").write_text(f"# {name}\n\nA figure.\n", encoding="utf-8")
    (artifact / f"{name}_content_list.json").write_text(
        json.dumps(
            [
                {
                    "type": "text",
                    "text": f"{name} body text",
                    "page_idx": page_index,
                },
                {
                    "type": "image",
                    "img_path": "images/figure.png",
                    "image_caption": [f"{name} figure"],
                    "page_idx": page_index,
                },
            ]
        ),
        encoding="utf-8",
    )
    Image.new("RGB", (4, 3), color=(20, 90, 160)).save(artifact / "images" / "figure.png")
    if origin_pages is not None:
        origin = artifact / f"{name}_origin.pdf"
        _make_pdf(origin, origin_pages, "different origin")
    return artifact, artifact / "images" / "figure.png"


def test_import_uses_source_pdf_key_and_manifest_is_idempotent(tmp_path: Path) -> None:
    source = tmp_path / "kb" / "raw" / "source.pdf"
    _make_pdf(source, 2, "source")
    artifact, _ = _make_artifact(tmp_path, name="book", page_index=0, origin_pages=2)
    cache_root = tmp_path / "parse-cache"
    signature = "test-signature"

    first = importer.import_mineru_cache(source, artifact, cache_root, signature=signature)
    assert first["status"] == "imported"
    source_hash = cache.source_hash_from_path(source)
    assert source_hash == first["source_hash"]
    target = cache.signature_dir(cache_root, source_hash, signature)
    assert Path(first["cache_dir"]) == target
    origin = artifact / "book_origin.pdf"
    assert cache.source_hash_from_path(origin) != source_hash

    manifest = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["engine"] == "mineru"
    assert manifest["signature"] == signature
    assert manifest["source_hash"] == source_hash
    assert manifest["import_source"] == str(artifact.resolve())
    assert manifest["import_kind"] == "local_mineru_artifact"
    assert manifest["created_at"]

    markdown, blocks, asset_dir = cache.load_ir(target)
    assert markdown.startswith("# book")
    assert blocks is not None and blocks[1]["img_path"] == str(asset_dir / "figure.png")
    parsed = ParsedDocument(
        markdown=markdown,
        blocks=blocks,
        asset_dir=asset_dir,
        source_hash=source_hash,
        parser_signature=signature,
        engine="mineru",
    )
    documents = build_pdf_documents(source, parsed, tmp_path / "kb")
    assert [(doc.metadata["page_index"], doc.metadata["page"]) for doc in documents] == [
        (0, 1),
        (1, 2),
    ]

    manifest_before = (target / "manifest.json").read_bytes()
    second = importer.import_mineru_cache(source, artifact, cache_root, signature=signature)
    assert second["status"] == "already_exists"
    assert (target / "manifest.json").read_bytes() == manifest_before


def test_out_of_range_page_is_rejected_without_partial_cache_directory(
    tmp_path: Path,
) -> None:
    source = tmp_path / "kb" / "raw" / "source.pdf"
    _make_pdf(source, 2, "source")
    artifact, _ = _make_artifact(tmp_path, name="overflow", page_index=2)
    cache_root = tmp_path / "parse-cache"
    signature = "range-test"

    result = importer.import_mineru_cache(source, artifact, cache_root, signature=signature)
    assert result["status"] == "failed"
    assert "exceeds PDF page range" in result["error"]
    assert not cache.signature_dir(
        cache_root, cache.source_hash_from_path(source), signature
    ).exists()
    assert not list(cache_root.rglob(".*.failed-*"))


def test_ready_but_incomplete_cache_is_preserved_until_force(tmp_path: Path, capsys) -> None:
    source = tmp_path / "kb" / "raw" / "source.pdf"
    _make_pdf(source, 1, "source")
    artifact, _ = _make_artifact(tmp_path, name="existing", page_index=0)
    cache_root = tmp_path / "parse-cache"
    signature = "existing-incomplete"
    target = cache.signature_dir(cache_root, cache.source_hash_from_path(source), signature)
    target.mkdir(parents=True)
    (target / "doc.md").write_text("# partial\n", encoding="utf-8")
    cache.write_manifest(
        target,
        {
            "engine": "mineru",
            "signature": signature,
            "source_hash": cache.source_hash_from_path(source),
        },
    )
    manifest_before = (target / "manifest.json").read_bytes()
    markdown_before = (target / "doc.md").read_bytes()

    result = importer.import_mineru_cache(source, artifact, cache_root, signature=signature)

    assert result["status"] == "failed"
    assert result["reason"] == "existing_incomplete"
    assert "--force" in result["error"]
    assert (target / "manifest.json").read_bytes() == manifest_before
    assert (target / "doc.md").read_bytes() == markdown_before
    assert not (target / "doc_content_list.json").exists()

    exit_code = importer.main(
        [
            str(source),
            str(artifact),
            str(cache_root),
            "--signature",
            signature,
            "--force",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "imported"
    assert (target / "doc_content_list.json").is_file()
    assert (target / "images" / "figure.png").is_file()
    assert (
        json.loads((target / "manifest.json").read_text(encoding="utf-8"))["import_kind"]
        == importer.IMPORT_KIND
    )


def test_unready_cache_directory_is_replaced_without_force(tmp_path: Path) -> None:
    source = tmp_path / "kb" / "raw" / "source.pdf"
    _make_pdf(source, 1, "source")
    artifact, _ = _make_artifact(tmp_path, name="unready", page_index=0)
    cache_root = tmp_path / "parse-cache"
    signature = "unready"
    target = cache.signature_dir(cache_root, cache.source_hash_from_path(source), signature)
    target.mkdir(parents=True)
    (target / "stale.txt").write_text("unfinished parse", encoding="utf-8")

    result = importer.import_mineru_cache(source, artifact, cache_root, signature=signature)

    assert result["status"] == "imported"
    assert not (target / "stale.txt").exists()
    assert (target / "doc.md").is_file()


def test_batch_import_reports_a_failed_book_and_still_imports_the_next(
    tmp_path: Path,
) -> None:
    good_source = tmp_path / "sources" / "good.pdf"
    bad_source = tmp_path / "sources" / "bad.pdf"
    _make_pdf(good_source, 1, "good")
    _make_pdf(bad_source, 1, "bad")
    good_artifact, _ = _make_artifact(tmp_path, name="good", page_index=0)
    bad_artifact, _ = _make_artifact(tmp_path, name="bad", page_index=1)
    manifest_path = tmp_path / "batch.json"
    manifest_path.write_text(
        json.dumps(
            {
                "cache_root": "parse-cache",
                "signature": "batch-test",
                "books": [
                    {
                        "name": "bad",
                        "source_pdf": "sources/bad.pdf",
                        "artifact_dir": "artifacts/bad",
                    },
                    {
                        "name": "good",
                        "source_pdf": "sources/good.pdf",
                        "artifact_dir": "artifacts/good",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    cache_root = tmp_path / "parse-cache"

    report = importer.run_batch(importer.load_batch_manifest(manifest_path))

    assert report["ok"] is False
    assert report["failed"] == 1
    assert report["imported"] == 1
    by_name = {item["name"]: item for item in report["books"]}
    assert by_name["bad"]["status"] == "failed"
    assert by_name["good"]["status"] == "imported"
    assert cache.signature_dir(
        cache_root, cache.source_hash_from_path(good_source), "batch-test"
    ).is_dir()
    assert not cache.signature_dir(
        cache_root, cache.source_hash_from_path(bad_source), "batch-test"
    ).exists()
    assert good_artifact.is_dir() and bad_artifact.is_dir()


def test_explicit_signature_does_not_require_adapter_engine_version(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "kb" / "raw" / "source.pdf"
    _make_pdf(source, 1, "source")
    artifact, _ = _make_artifact(tmp_path, name="manual-version", page_index=0)
    monkeypatch.setattr(
        importer, "mineru_signature", lambda: pytest.fail("explicit signature must bypass default")
    )

    result = importer.import_mineru_cache(
        source, artifact, tmp_path / "parse-cache", signature="manual-signature"
    )

    assert result["status"] == "imported"
    assert result["signature"] == "manual-signature"


def test_default_signature_import_is_readable_by_cache_only_engine(tmp_path: Path) -> None:
    parser = importer.get_parser("mineru")
    signature = parser.signature(parser.resolve_config()).hash()
    assert importer.mineru_signature() == signature
    source = tmp_path / "source.pdf"
    _make_pdf(source, 1, "source")
    artifact, _ = _make_artifact(tmp_path, name="default-signature", page_index=0)
    root = tmp_path / "parse-cache"

    result = importer.import_mineru_cache(source, artifact, root)

    assert result["status"] == "imported"
    assert result["signature"] == signature
    assert cache.lookup_with_fallback(
        root, cache.source_hash_from_path(source), signature, "mineru"
    ) == Path(result["cache_dir"])


@pytest.mark.parametrize(
    "symlink_part", ["markdown", "content_list", "images_dir", "nested_dir", "nested_file"]
)
def test_symlink_anywhere_in_artifact_fails_without_partial_cache(
    tmp_path: Path, symlink_part: str
) -> None:
    source = tmp_path / "kb" / "raw" / "source.pdf"
    _make_pdf(source, 1, "source")
    artifact, image = _make_artifact(tmp_path, name="links", page_index=0)
    outside = tmp_path / "outside"
    outside.mkdir()

    if symlink_part == "markdown":
        link = artifact / "links.md"
        external = outside / "links.md"
        link.rename(external)
        link.symlink_to(external)
    elif symlink_part == "content_list":
        link = artifact / "links_content_list.json"
        external = outside / "links_content_list.json"
        link.rename(external)
        link.symlink_to(external)
    elif symlink_part == "images_dir":
        link = artifact / "images"
        external = outside / "images"
        link.rename(external)
        link.symlink_to(external, target_is_directory=True)
    elif symlink_part == "nested_dir":
        external = outside / "nested"
        external.mkdir()
        (artifact / "images" / "nested").symlink_to(external, target_is_directory=True)
    else:
        external = outside / "extra.png"
        external.write_bytes(image.read_bytes())
        (artifact / "images" / "extra.png").symlink_to(external)

    cache_root = tmp_path / "parse-cache"
    result = importer.import_mineru_cache(source, artifact, cache_root, signature="symlink-test")

    assert result["status"] == "failed"
    assert result["reason"] == "symlink_in_artifact"
    assert "symbolic link" in result["error"]
    assert not cache_root.exists()


def test_cli_accepts_explicit_cache_root_and_signature(tmp_path: Path, capsys) -> None:
    source = tmp_path / "source.pdf"
    _make_pdf(source, 1, "cli")
    artifact, _ = _make_artifact(tmp_path, name="cli", page_index=0)
    cache_root = tmp_path / "parse-cache"

    exit_code = importer.main(
        [
            str(source),
            str(artifact),
            str(cache_root),
            "--signature",
            "cli-test",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "imported"
    assert Path(report["cache_dir"]).is_dir()
