from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.rag import source_pages
from deeptutor.services.rag.pipelines.library_search import parse_signatures
from scripts.migrate import copy_parse_artifacts as migration


def _library(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    library = tmp_path / "library"
    version = library / "version-1"
    version.mkdir(parents=True)
    ids = {"guide.pdf": "document-guide", "nested/notes.pdf": "document-notes"}
    (library / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_documents": {
                    path: {"document_id": document_id, "path": path}
                    for path, document_id in ids.items()
                }
            }
        ),
        encoding="utf-8",
    )
    parse_signatures.write_parse_signatures(
        version,
        {
            "guide.pdf": {
                "source_digest": "a" * 64,
                "engine": "synthetic",
                "parser_signature": "parser-a",
            },
            "nested/notes.pdf": {
                "source_digest": "b" * 64,
                "engine": "synthetic",
                "parser_signature": "parser-b",
            },
        },
    )
    source_pages.persist_page_catalog(
        [
            type(
                "Page",
                (),
                {
                    "metadata": {
                        "source_schema_version": 1,
                        "document_key": path,
                        "source_digest": digest,
                        "page_index": index,
                        "page_count": count,
                    }
                    | ({"file_path": "not persisted"} if index == 0 else {}),
                },
            )()
            for path, digest, count in (
                ("guide.pdf", "a" * 64, 2),
                ("nested/notes.pdf", "b" * 64, 1),
            )
            for index in range(count)
        ],
        version,
    )
    return library, version, ids


def _version_snapshot(version: Path) -> dict[str, bytes]:
    return {
        path.relative_to(version).as_posix(): path.read_bytes()
        for path in version.rglob("*")
        if path.is_file()
    }


def test_copy_rekeys_both_files_and_backend_readers_see_them(tmp_path: Path, capsys) -> None:
    library, version, ids = _library(tmp_path)
    before = _version_snapshot(version)

    assert migration.main(["--version-dir", str(version)]) == 0

    target = source_pages.parse_artifacts_dir(library)
    assert set(parse_signatures.read_parse_signatures(target)) == set(ids.values())
    pages = source_pages.page_catalog(target)
    assert {page["document_key"] for page in pages} == set(ids.values())
    assert _version_snapshot(version) == before
    output = capsys.readouterr().out
    assert "parse_signatures.json: source entries=2 target entries=2" in output
    assert "source_pages.json: source entries=3 target entries=3" in output


def test_copy_is_idempotent_and_verify_accepts_equal_targets(tmp_path: Path) -> None:
    _library(tmp_path)
    version = tmp_path / "library" / "version-1"

    assert migration.main(["--version-dir", str(version)]) == 0
    target_snapshot = _version_snapshot(tmp_path / "library" / "parse_artifacts")
    assert migration.main(["--version-dir", str(version)]) == 0
    assert _version_snapshot(tmp_path / "library" / "parse_artifacts") == target_snapshot
    assert migration.main(["--version-dir", str(version), "--verify"]) == 0


def test_unregistered_path_aborts_without_writing(tmp_path: Path, capsys) -> None:
    library, version, _ = _library(tmp_path)
    records = json.loads((version / parse_signatures.PARSE_SIGNATURES_FILENAME).read_text())
    records["documents"]["unknown.pdf"] = records["documents"]["guide.pdf"]
    (version / parse_signatures.PARSE_SIGNATURES_FILENAME).write_text(json.dumps(records))

    assert migration.main(["--version-dir", str(version)]) == 1
    assert not source_pages.parse_artifacts_dir(library).exists()
    assert "unknown.pdf" in capsys.readouterr().err


def test_differing_target_aborts_without_writing_other_file(tmp_path: Path) -> None:
    library, version, _ = _library(tmp_path)
    target = source_pages.parse_artifacts_dir(library)
    target.mkdir()
    (target / parse_signatures.PARSE_SIGNATURES_FILENAME).write_text("{}")

    assert migration.main(["--version-dir", str(version)]) == 1
    assert not (target / source_pages.CATALOG_FILENAME).exists()
    assert (target / parse_signatures.PARSE_SIGNATURES_FILENAME).read_text() == "{}"


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    library, version, _ = _library(tmp_path)
    before = sorted(path.relative_to(library).as_posix() for path in library.rglob("*"))

    assert migration.main(["--version-dir", str(version), "--dry-run"]) == 0

    assert sorted(path.relative_to(library).as_posix() for path in library.rglob("*")) == before


def test_legacy_page_without_page_index_aborts_without_writing(tmp_path: Path, capsys) -> None:
    library, version, _ = _library(tmp_path)
    catalog_path = version / source_pages.CATALOG_FILENAME
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["pages"].append(
        {
            "source_schema_version": source_pages.SOURCE_SCHEMA_VERSION,
            "document_key": "guide.pdf",
            "source_digest": "a" * 64,
        }
    )
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    assert migration.main(["--version-dir", str(version)]) == 1

    assert not source_pages.parse_artifacts_dir(library).exists()
    assert "guide.pdf page_index=<missing>" in capsys.readouterr().err


def test_rendering_does_not_create_anything_under_home(tmp_path: Path, monkeypatch) -> None:
    library, version, _ = _library(tmp_path)
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    assert migration.main(["--version-dir", str(version), "--dry-run"]) == 0

    assert list(fake_home.iterdir()) == []
    assert not source_pages.parse_artifacts_dir(library).exists()


def test_version_dir_must_be_a_direct_version_directory(tmp_path: Path) -> None:
    library, _, _ = _library(tmp_path)
    outside = tmp_path / "version-1"
    outside.mkdir()

    assert migration.main(["--version-dir", str(library / "raw")]) == 1
    assert migration.main(["--version-dir", str(outside)]) == 1


def test_an_unwritten_registry_is_only_accepted_for_a_preview(tmp_path: Path) -> None:
    library, version, ids = _library(tmp_path)
    (library / "metadata.json").write_text("{}", encoding="utf-8")

    preview = migration.run(version, dry_run=True, path_to_id=ids)

    assert preview.code == 0
    assert preview.summary["actions"] == {
        parse_signatures.PARSE_SIGNATURES_FILENAME: "write",
        source_pages.CATALOG_FILENAME: "write",
    }
    assert not source_pages.parse_artifacts_dir(library).exists()
    with pytest.raises(ValueError, match="Only a dry run"):
        migration.run(version, path_to_id=ids)
