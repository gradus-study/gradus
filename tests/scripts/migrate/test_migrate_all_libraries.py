"""Migrating every library, public and per account, into a real library search service.

The vectors step runs in the service's own interpreter (``LIBRARY_SEARCH_TEST_PYTHON``) and
the registry and parse steps in the backend's, as the two passes run in their two images.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess

import httpx
import numpy as np
import pytest

from deeptutor.knowledge.document_registry import document_registry
from deeptutor.services.rag import source_pages
from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid.numpy_dense import encode_sq8, train_sq8
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from scripts.migrate import migrate_all_libraries as migration
from tests._support.library_search_service import ModelServer, SearchService

ROOT = Path(__file__).resolve().parents[3]

# (where, documents and their passages, whether the library has a dense export)
LIBRARIES = {
    "textbook": (
        "knowledge_bases/textbook",
        {
            "signals/chapter-one.md": [
                "zirconium sampling theorem",
                "zirconium aliasing aliasing filter",
            ]
        },
        True,
    ),
    "notes": (
        "users/student-a/knowledge_bases/notes",
        {"lecture.md": ["vanadium convolution notes"]},
        False,
    ),
    "drafts": (
        "users/student-b/knowledge_bases/drafts",
        {"draft.md": ["tellurium laplace draft"], "second.md": ["tellurium pole draft"]},
        True,
    ),
}
# Passage words, document names, account and library folder names: none may reach the log.
PRIVATE_WORDS = (
    "zirconium",
    "vanadium",
    "tellurium",
    "chapter-one",
    "lecture",
    "draft.md",
    "student-a",
    "student-b",
    "knowledge_bases",
)


class Embedder:
    """Embeds a passage ending in ``vector <i>`` as the i-th unit vector."""

    async def embed(self, texts, **_kwargs):
        values = np.zeros((len(texts), 1024), dtype="float32")
        for row, text in enumerate(texts):
            values[row, int(text.rsplit(" ", 1)[1])] = 1
        return values


def _legacy_library(data_dir: Path, name: str, offset: int, *, identical: bool = False) -> Path:
    relative, documents, dense_export = LIBRARIES[name]
    directory = data_dir / relative
    version = directory / "version-1"
    version.mkdir(parents=True)
    connection = sqlite3.connect(storage.database_path(version))
    storage.LocatorSchema.define(connection)
    pages = []
    signatures = {}
    for number, (path, texts) in enumerate(documents.items()):
        digest = f"{offset + number:064x}"
        storage.replace_document(
            connection,
            document_key=path,
            chunks=[
                {
                    "document_key": path,
                    "source_digest": digest,
                    "file_name": Path(path).name,
                    "page_index": page,
                    "page": page + 1,
                    "locator_kind": "page",
                    "content": f"{text} vector {offset + number * 10 + page}",
                }
                for page, text in enumerate(texts)
                for _ in range((3 if number == 0 else 2) if identical else 1)
            ],
        )
        signatures[path] = {
            "source_digest": digest,
            "engine": "synthetic",
            "parser_signature": "parser",
        }
        pages += [
            type(
                "Page",
                (),
                {
                    "metadata": {
                        "source_schema_version": source_pages.SOURCE_SCHEMA_VERSION,
                        "document_key": path,
                        "source_digest": digest,
                        "page_index": page,
                        "page_count": len(texts),
                    }
                },
            )()
            for page in range(len(texts))
        ]
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(version)
    storage.write_parse_signatures(version, signatures)
    source_pages.persist_page_catalog(pages, version)
    if dense_export and identical:
        # These fixtures need a format-2 snapshot, not the asynchronous build lifecycle.
        with sqlite3.connect(storage.database_path(version)) as snapshot:
            rows = snapshot.execute("SELECT id, content FROM chunks ORDER BY id").fetchall()
            fingerprint = dense.fingerprint(snapshot)
        vectors = np.zeros((len(rows), 1024), dtype=np.float32)
        for index, (_, text) in enumerate(rows):
            vectors[index, int(text.rsplit(" ", 1)[1])] = 1
        centroid, parameters = train_sq8(vectors)
        manifest = {
            "format": 2,
            "quantizer": "QT_8bit",
            "by_residual": True,
            "dimensions": 1024,
            "model": "synthetic",
            "count": len(rows),
            "fingerprint": fingerprint,
        }
        for key, array in {
            "codes": encode_sq8(vectors, centroid, parameters),
            "ids": np.array([row[0] for row in rows], dtype=np.int64),
            "parameters": parameters,
            "centroid": centroid,
        }.items():
            manifest[key] = f"{key}.npy"
            np.save(version / manifest[key], array, allow_pickle=False)
        (version / "bge_m3.numpy.manifest.json").write_text(json.dumps(manifest))
    elif dense_export:
        asyncio.run(
            dense.build_index(
                version,
                Embedder(),
                batch_size=8,
                embed_url="http://embedder.invalid/embeddings",
                key_env="SYNTHETIC_EMBED_KEY",
                embed_model="synthetic",
            )
        )
    (directory / "metadata.json").write_text(json.dumps({"name": name}), encoding="utf-8")
    return directory


@pytest.fixture
def service_python() -> str:
    python = os.environ.get("LIBRARY_SEARCH_TEST_PYTHON", "")
    if not python:
        pytest.fail(
            "Set LIBRARY_SEARCH_TEST_PYTHON to a CPython 3.14 interpreter installed "
            "with requirements/library-search-service.txt."
        )
    return python


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    for offset, name in enumerate(LIBRARIES):
        _legacy_library(data, name, offset * 100)
    # A library made after the switch has no index version and is not touched.
    (data / "users/student-b/knowledge_bases/new").mkdir(parents=True)
    return data


def _service_pass(python: str, data: Path, stores: Path, *extra: str) -> tuple[int, list, str]:
    completed = subprocess.run(
        [
            python,
            "scripts/migrate/migrate_all_libraries.py",
            "--data-dir",
            str(data),
            "--store-root",
            str(stores),
            "--steps",
            "vectors",
            *extra,
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHON_GIL": "1"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    lines = [json.loads(line) for line in completed.stdout.splitlines()]
    return completed.returncode, lines, completed.stdout + completed.stderr


def _backend_pass(data: Path, stores: Path, capsys, *extra: str) -> tuple[int, list, str]:
    code = migration.main(
        [
            "--data-dir",
            str(data),
            "--store-root",
            str(stores),
            "--steps",
            "registry,parse",
            *extra,
        ]
    )
    captured = capsys.readouterr()
    lines = [json.loads(line) for line in captured.out.splitlines()]
    return code, lines, captured.out + captured.err


def _by_scope_and_status(lines: list) -> list[tuple[str, str]]:
    return sorted((line["scope"], line["status"]) for line in lines if "library" in line)


def _label(data: Path, name: str) -> str:
    metadata = json.loads((data / LIBRARIES[name][0] / "metadata.json").read_text())
    return metadata["library_search_label"]


def _tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@contextmanager
def _running_service(root: Path, python: str) -> Iterator[SearchService]:
    models = ModelServer()
    models.start()
    service = SearchService(root, python, models)
    try:
        service.start()
        yield service
    finally:
        service.close()
        models.close()


def _post(service: SearchService, path: str, payload: dict) -> dict:
    response = httpx.post(
        service.url + path,
        headers={"Authorization": f"Bearer {service.token}"},
        json=payload,
        timeout=10,
        trust_env=False,
    )
    response.raise_for_status()
    return response.json()


def _keyword_hits(service: SearchService, label: str, word: str) -> list[str]:
    response = _post(
        service,
        "/internal/lib/search",
        {
            "schema_version": "lib.search.v2",
            "library_ids": [label],
            "plan": {
                "question": word,
                "keyword_queries": [
                    {
                        "query": word,
                        "lane": "test",
                        "recall_count": 10,
                        "document_keys": None,
                        "document_weights": {},
                    }
                ],
                "vector_mode": "disabled",
                "candidate_cap": 10,
            },
            "exclude_chunk_ids": [],
            "exclude_document_keys": [],
            "exclude_content_hashes": [],
            "exclude_pages": {},
            "limit": 10,
        },
    )
    return [row["document_key"] for row in response["results"]]


def test_public_and_account_libraries_are_served_after_both_passes(
    tmp_path: Path, data_dir: Path, service_python: str, capsys
) -> None:
    stores = tmp_path / "search" / "stores"
    backend_versions = {
        name: _tree(data_dir / relative / "version-1")
        for name, (relative, _, _) in LIBRARIES.items()
    }

    code, lines, log = _service_pass(service_python, data_dir, stores)
    assert code == 0, log
    assert _by_scope_and_status(lines) == [("public", "ok"), ("user", "ok"), ("user", "ok")]
    assert lines[-1]["summary"] == {
        "dry_run": False,
        "failed": 0,
        "libraries": 3,
        "ok": 3,
        "steps": ["vectors"],
        "unchanged": 0,
    }
    written = {line["steps"]["vectors"]["written"] for line in lines if "library" in line}
    assert written == {0, 2}
    code, lines, backend_log = _backend_pass(data_dir, stores, capsys)
    assert code == 0, backend_log
    assert _by_scope_and_status(lines) == [("public", "ok"), ("user", "ok"), ("user", "ok")]

    for word in PRIVATE_WORDS:
        assert word not in log + backend_log
    for name, (relative, _, _) in LIBRARIES.items():
        assert _tree(data_dir / relative / "version-1") == backend_versions[name]

    with _running_service(tmp_path / "search", service_python) as service:
        labels = {name: _label(data_dir, name) for name in LIBRARIES}
        status = _post(
            service,
            "/internal/lib/status",
            {"schema_version": "lib.status.v1", "library_ids": list(labels.values())},
        )
        states = {row["library_id"]: row["vector_state"] for row in status["libraries"]}
        assert states == {
            labels["textbook"]: "ready",
            labels["notes"]: "disabled",
            labels["drafts"]: "ready",
        }
        for name, word, paths in (
            ("textbook", "zirconium", {"signals/chapter-one.md"}),
            ("notes", "vanadium", {"lecture.md"}),
            ("drafts", "tellurium", {"draft.md", "second.md"}),
        ):
            registry = document_registry(data_dir / LIBRARIES[name][0] / "metadata.json")
            hits = _keyword_hits(service, labels[name], word)
            assert {registry[document]["path"] for document in hits} == paths
        # The service accepts a new document into a migrated library before the rerun.
        _post(
            service,
            "/internal/lib/add_document",
            {
                "schema_version": "lib.add_document.v1",
                "library_id": labels["notes"],
                "document_key": "00000000-0000-4000-8000-0000000000aa",
                "vector_enabled": False,
                "figures": [],
                "passages": [
                    {
                        "chunk_id": "00000000-0000-4000-8000-0000000000ab",
                        "text": "hafnium uploaded after the migration",
                        "search_view": "hafnium uploaded after the migration",
                        "page_index": 0,
                        "source_digest": "synthetic-upload",
                        "file_name": "upload.md",
                        "page": 1,
                        "page_label": "1",
                        "locator_kind": "page",
                        "block_ids": [],
                        "page_source": "parsed",
                        "alignment_score": None,
                        "alignment_method": None,
                        "reference_text": "",
                        "section": None,
                        "ordinal": 0,
                        "metadata": {},
                    }
                ],
            },
        )

    code, lines, log = _service_pass(service_python, data_dir, stores)
    assert code == 0, log
    assert _by_scope_and_status(lines) == [
        ("public", "unchanged"),
        ("user", "unchanged"),
        ("user", "unchanged"),
    ]
    with _running_service(tmp_path / "search", service_python) as service:
        assert _keyword_hits(service, labels["notes"], "hafnium") == [
            "00000000-0000-4000-8000-0000000000aa"
        ]


def test_repeating_both_passes_changes_no_file(
    tmp_path: Path, data_dir: Path, service_python: str, capsys
) -> None:
    stores = tmp_path / "stores"
    assert _service_pass(service_python, data_dir, stores)[0] == 0
    assert _backend_pass(data_dir, stores, capsys)[0] == 0
    before = (_tree(data_dir), _tree(stores))

    code, lines, log = _service_pass(service_python, data_dir, stores)
    assert code == 0, log
    assert lines[-1]["summary"]["unchanged"] == 3
    code, lines, log = _backend_pass(data_dir, stores, capsys)
    assert code == 0, log
    assert lines[-1]["summary"]["unchanged"] == 3

    assert (_tree(data_dir), _tree(stores)) == before

    # Earlier releases kept a repeated term once; the refresh restores it in the copy only.
    code, lines, log = _service_pass(service_python, data_dir, stores, "--refresh-search-terms")
    assert code == 0, log
    refreshed = {
        line["scope"]: (line["status"], line["steps"]["vectors"]["search_terms"]["changed"])
        for line in lines
        if "library" in line and line["scope"] == "public"
    }
    assert refreshed == {"public": ("ok", 1)}
    assert _tree(data_dir) == before[0]
    code, lines, log = _service_pass(service_python, data_dir, stores, "--refresh-search-terms")
    assert lines[-1]["summary"]["unchanged"] == 3


@pytest.mark.parametrize("dense_export", [True, False])
def test_identical_passages_merge_before_both_passes_and_stay_merged(
    tmp_path: Path, service_python: str, capsys, dense_export: bool
) -> None:
    data = tmp_path / "backend"
    directory = _legacy_library(data, "drafts", 0, identical=True)
    if not dense_export:
        (directory / "version-1/bge_m3.numpy.manifest.json").unlink()
    stores = tmp_path / "stores"
    before = _tree(data)
    code, preview, log = _service_pass(service_python, data, stores, "--dry-run")
    assert code == 0, log
    assert _tree(data) == before
    assert not stores.exists()

    code, actual, log = _service_pass(service_python, data, stores, "--refresh-search-terms")
    assert code == 0, log
    before_repeat = _tree(stores)
    code, repeated, repeat_log = _service_pass(service_python, data, stores)
    assert code == 0, repeat_log
    assert repeated[0]["steps"]["vectors"]["duplicates_removed"] == 0
    assert repeated[0]["steps"]["vectors"]["written"] == 0
    assert _tree(stores) == before_repeat
    code, _, backend_log = _backend_pass(data, stores, capsys)
    assert code == 0, backend_log
    planned, imported = preview[0]["steps"]["vectors"], actual[0]["steps"]["vectors"]
    assert planned["passages"] == imported["passages"] == 2
    assert planned["duplicates_removed"] == imported["duplicates_removed"] == 3
    assert planned["matched"] == imported["written"] == (2 if dense_export else 0)
    label = actual[0]["library"]
    reopened = subprocess.run(
        [
            service_python,
            "-c",
            "import sys; from pathlib import Path; "
            "from library_search_service.storage.library import LibraryRegistry; "
            "r=LibraryRegistry(Path(sys.argv[1])); "
            "[r.open(sys.argv[2], create=False).close() for _ in range(3)]",
            str(stores),
            label,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert reopened.returncode == 0, reopened.stderr
    with sqlite3.connect(stores / "service-row-ids.sqlite3") as connection:
        mapped = {
            row[0]
            for row in connection.execute(
                "SELECT new_id FROM library_id_map WHERE entity_kind='document' "
                "AND library_label=?",
                (label,),
            )
        }
    with sqlite3.connect(stores / f"{label}.sqlite3") as connection:
        assert {
            row[0] for row in connection.execute("SELECT document_key FROM library_documents")
        } == mapped
        assert connection.execute("SELECT id FROM chunks ORDER BY id").fetchall() == [(1,), (4,)]
        assert connection.execute("SELECT rowid FROM chunks_fts ORDER BY rowid").fetchall() == [
            (1,),
            (4,),
        ]
        assert connection.execute("SELECT count(*) FROM library_passages").fetchone() == (2,)
        assert connection.execute("SELECT count(*) FROM library_vectors").fetchone() == (
            2 if dense_export else 0,
        )
    assert set(document_registry(directory / "metadata.json")) == mapped
    for word in PRIVATE_WORDS:
        assert word not in log + backend_log
    # A registered library must also remain unchanged on subsequent passes.
    before = (_tree(data), _tree(stores))
    assert _service_pass(service_python, data, stores)[0] == 0
    assert _backend_pass(data, stores, capsys)[0] == 0
    assert (_tree(data), _tree(stores)) == before


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_published_store_with_resurrected_legacy_ids_requires_backup_restore(
    tmp_path: Path, service_python: str, dry_run: bool
) -> None:
    data = tmp_path / "backend"
    directory = _legacy_library(data, "drafts", 0, identical=True)
    stores = tmp_path / "stores"
    label = migration.discover(data)[0].label
    # Use the old import entry point and real schema initialization to reproduce the damage.
    completed = subprocess.run(
        [
            service_python,
            "-c",
            "import shutil,sys; from pathlib import Path; "
            "from library_search_service.storage.library import LibraryRegistry; "
            "from scripts.migrate.import_library_vectors import import_vectors; "
            "v,s,label=Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3]; "
            "s.mkdir(); shutil.copyfile(v/'fulltext_index.sqlite3',s/(label+'.sqlite3')); "
            "r=LibraryRegistry(s); import_vectors(v,r,label,dry_run=False); "
            "r.open(label,create=False).close()",
            str(directory / "version-1"),
            str(stores),
            label,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    with sqlite3.connect(stores / f"{label}.sqlite3") as connection:
        assert connection.execute("SELECT count(*) FROM library_documents").fetchone() == (4,)
        assert connection.execute("SELECT count(*) FROM library_passages").fetchone() == (4,)
    before = (_tree(data), _tree(stores))

    code, lines, log = _service_pass(
        service_python, data, stores, *(["--dry-run"] if dry_run else [])
    )

    assert code == 1, log
    assert lines[0]["failed_step"] == "vectors"
    assert "restore the service data directory from the backup and rerun" in lines[0]["error"]
    assert (_tree(data), _tree(stores)) == before
    for word in PRIVATE_WORDS:
        assert word not in log


def test_a_failing_library_is_reported_and_the_others_are_migrated(
    tmp_path: Path, data_dir: Path, service_python: str, capsys
) -> None:
    drafts = data_dir / LIBRARIES["drafts"][0]
    with sqlite3.connect(storage.database_path(drafts / "version-1")) as connection:
        # The text no longer matches the snapshot the dense export was built from.
        connection.execute("UPDATE chunks SET content = content || ' edited'")
    drafts_metadata = (drafts / "metadata.json").read_bytes()
    stores = tmp_path / "stores"

    code, lines, log = _service_pass(service_python, data_dir, stores)

    assert code == 1, log
    failed = [line for line in lines if line.get("status") == "failed"]
    assert [(line["scope"], line["failed_step"]) for line in failed] == [("user", "vectors")]
    assert "fingerprint does not match" in failed[0]["error"]
    assert lines[-1]["summary"]["ok"] == 2
    assert lines[-1]["summary"]["failed"] == 1
    assert not (stores / f"{failed[0]['library']}.sqlite3").exists()

    code, lines, log = _backend_pass(data_dir, stores, capsys)

    assert code == 1, log
    assert [
        (line["library"], line["failed_step"]) for line in lines if line.get("status") == "failed"
    ] == [(failed[0]["library"], "registry")]
    assert (drafts / "metadata.json").read_bytes() == drafts_metadata
    for name in ("textbook", "notes"):
        library = data_dir / LIBRARIES[name][0]
        assert document_registry(library / "metadata.json")
        assert source_pages.page_catalog(source_pages.parse_artifacts_dir(library))
    for word in PRIVATE_WORDS:
        assert word not in log


def test_dry_runs_report_counts_and_write_nothing(
    tmp_path: Path, data_dir: Path, service_python: str, capsys
) -> None:
    stores = tmp_path / "stores"
    before = _tree(data_dir)

    code, lines, log = _service_pass(service_python, data_dir, stores, "--dry-run")

    assert code == 0, log
    planned = {
        line["steps"]["vectors"]["passages"]: line["steps"]["vectors"]["matched"]
        for line in lines
        if "library" in line
    }
    assert planned == {2: 2, 1: 0}
    assert all(line["steps"]["vectors"]["copied_bytes"] > 0 for line in lines if "library" in line)
    assert _tree(data_dir) == before
    assert not stores.exists()

    code, lines, log = _service_pass(
        service_python, data_dir, stores, "--dry-run", "--steps", "vectors,registry,parse"
    )
    assert code == 0, log
    assert {
        (line["steps"]["registry"]["action"], line["steps"]["parse"]["action"])
        for line in lines
        if "library" in line
    } == {("waits_for_vectors", "waits_for_vectors")}
    assert _tree(data_dir) == before
    assert not stores.exists()

    assert _service_pass(service_python, data_dir, stores)[0] == 0
    before = (_tree(data_dir), _tree(stores))

    code, lines, log = _backend_pass(data_dir, stores, capsys, "--dry-run")

    assert code == 0, log
    documents = sorted(
        line["steps"]["registry"]["documents"] for line in lines if "library" in line
    )
    assert documents == [1, 1, 2]
    actions = {
        action
        for line in lines
        if "library" in line
        for action in line["steps"]["parse"]["actions"].values()
    }
    assert actions == {"write"}
    assert (_tree(data_dir), _tree(stores)) == before


def test_backend_pass_before_the_service_pass_fails_each_library(
    tmp_path: Path, data_dir: Path
) -> None:
    library = migration.discover(data_dir)[0]
    record = migration.migrate_library(
        library, tmp_path / "stores", ["registry", "parse"], dry_run=True, search_terms=False
    )
    assert (record["status"], record["failed_step"]) == ("failed", "registry")
    assert "import id map does not exist" in record["error"]


def test_libraries_are_found_in_every_account_and_need_a_published_version(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    building = data / "users/student-c/knowledge_bases/unfinished/version-2"
    building.mkdir(parents=True)
    (building / "fulltext_index.sqlite3").write_bytes(b"")
    (building / "meta.json").write_text(json.dumps({"state": "building"}))
    (building.parent / "metadata.json").write_text("[]")

    found = migration.discover(data)

    assert [(library.scope, library.problem) for library in found] == [
        ("user", "metadata.json is not an object")
    ]
    with pytest.raises(migration.StepFailed, match="no published full-text version"):
        migration.published_version(building.parent)
    assert found[0].label == migration.discover(data)[0].label


def _version(library: Path, number: int, meta: str | None, *, building: bool = False) -> None:
    version = library / f"version-{number}"
    version.mkdir(parents=True)
    (version / "fulltext_index.sqlite3").write_bytes(b"")
    if meta is not None:
        (version / "meta.json").write_text(meta, encoding="utf-8")
    if building:
        (version / ".building.json").write_text("{}", encoding="utf-8")


def test_only_a_version_with_a_publish_record_is_chosen(tmp_path: Path) -> None:
    library = tmp_path / "library"
    _version(library, 1, json.dumps({"state": "published", "created_at": "2026-12-01"}))
    _version(library, 2, None)
    _version(library, 3, "{not json")
    _version(library, 4, json.dumps({"created_at": "2026-12-03"}))
    _version(library, 5, json.dumps(["published"]))
    _version(
        library, 6, json.dumps({"state": "published", "created_at": "2026-12-06"}), building=True
    )

    assert migration.published_version(library) == library / "version-1"

    (library / "version-1" / "meta.json").unlink()
    with pytest.raises(migration.StepFailed, match=r"6 versions refused"):
        migration.published_version(library)


@pytest.fixture
def unreadable(tmp_path: Path) -> Iterator[list[Path]]:
    locked: list[Path] = []
    yield locked
    for path in locked:
        path.chmod(0o755)


def test_an_unreadable_library_or_account_is_reported_on_its_own(
    tmp_path: Path, unreadable: list[Path]
) -> None:
    data = tmp_path / "data"
    for name in ("textbook", "hidden"):
        _version(data / "knowledge_bases" / name, 1, json.dumps({"state": "published"}))
    _version(data / "users/student-a/knowledge_bases/notes", 1, json.dumps({"state": "published"}))
    for library in data.glob("**/version-1"):
        (library.parent / "metadata.json").write_text("{}", encoding="utf-8")
    (data / "users/student-b/knowledge_bases").mkdir(parents=True)
    for path in (data / "knowledge_bases/hidden", data / "users/student-b/knowledge_bases"):
        path.chmod(0)
        unreadable.append(path)

    found = migration.discover(data)

    assert sorted((library.scope, library.problem) for library in found) == [
        ("public", ""),
        ("public", "PermissionError: Permission denied"),
        ("user", ""),
        ("user", "PermissionError: Permission denied"),
    ]
    failed = migration.migrate_library(
        next(library for library in found if library.problem),
        tmp_path / "stores",
        migration.STEPS,
        dry_run=True,
        search_terms=False,
    )
    assert (failed["status"], failed["failed_step"]) == ("failed", "discover")
    for word in ("hidden", "student-b", "knowledge_bases"):
        assert word not in json.dumps(failed)


def test_an_account_directory_without_permission_fails_on_its_own_in_the_service_runtime(
    data_dir: Path, tmp_path: Path, service_python: str, unreadable: list[Path]
) -> None:
    # CPython 3.14, which runs the service pass, answers ``is_dir()`` False here.
    locked = data_dir / "users/student-c"
    (locked / "knowledge_bases").mkdir(parents=True)
    locked.chmod(0)
    unreadable.append(locked)

    code, lines, output = _service_pass(service_python, data_dir, tmp_path / "stores", "--dry-run")

    assert code == 1
    failed = [line for line in lines if line.get("status") == "failed"]
    assert [(line["scope"], line["failed_step"]) for line in failed] == [("user", "discover")]
    assert lines[-1]["summary"]["libraries"] == len(LIBRARIES) + 1
    assert "student-c" not in output


def test_a_finished_in_place_library_is_moved_into_the_service_directory(
    tmp_path: Path, data_dir: Path, service_python: str, capsys
) -> None:
    stores = tmp_path / "stores"
    assert _service_pass(service_python, data_dir, stores)[0] == 0
    assert _backend_pass(data_dir, stores, capsys)[0] == 0
    label = _label(data_dir, "notes")
    # What an in-place import left: the store elsewhere and its place in the catalog.
    elsewhere = tmp_path / "in-place" / "fulltext_index.sqlite3"
    elsewhere.parent.mkdir()
    (stores / f"{label}.sqlite3").rename(elsewhere)
    with sqlite3.connect(stores / "service-row-ids.sqlite3") as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS library_locations (label TEXT PRIMARY KEY, path TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO library_locations VALUES (?, ?)", (label, str(elsewhere)))
    in_place = elsewhere.read_bytes()
    with sqlite3.connect(elsewhere) as connection:
        keys = sorted(
            row[0] for row in connection.execute("SELECT document_key FROM library_documents")
        )

    code, lines, log = _service_pass(service_python, data_dir, stores, "--refresh-search-terms")

    assert code == 0, log
    moved = next(line for line in lines if line.get("library") == label)
    assert (moved["status"], moved["steps"]["vectors"]["action"]) == ("ok", "relocate")
    assert elsewhere.read_bytes() == in_place
    with sqlite3.connect(stores / "service-row-ids.sqlite3") as connection:
        assert connection.execute("SELECT count(*) FROM library_locations").fetchone() == (0,)
    with sqlite3.connect(stores / f"{label}.sqlite3") as connection:
        assert (
            sorted(
                row[0] for row in connection.execute("SELECT document_key FROM library_documents")
            )
            == keys
        )
    assert _service_pass(service_python, data_dir, stores)[1][-1]["summary"]["unchanged"] == 3

    (stores / f"{label}.sqlite3").unlink()
    code, lines, _ = _service_pass(service_python, data_dir, stores)
    assert code == 1
    lost = next(line for line in lines if line.get("library") == label)
    assert (lost["failed_step"], lost["error"]) == (
        "vectors",
        "ValueError: metadata.json registers the library, but the service has no store for it.",
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--steps", "vectors,unknown"], "--steps takes"),
        (["--steps", ","], "--steps takes"),
    ],
)
def test_command_line_rejects_unknown_steps(tmp_path: Path, argv, message, capsys) -> None:
    with pytest.raises(SystemExit) as error:
        migration.main(["--data-dir", str(tmp_path), "--store-root", str(tmp_path), *argv])
    assert error.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "reported"),
    [
        (
            FileNotFoundError(2, "No such file or directory", "/data/users/student-a/notes.pdf"),
            "FileNotFoundError: No such file or directory",
        ),
        (KeyError("users/student-a/notes.pdf"), "KeyError"),
        (
            FileNotFoundError("The imported library store does not exist."),
            "FileNotFoundError: The imported library store does not exist.",
        ),
        (sqlite3.DatabaseError("file is not a database"), "DatabaseError: file is not a database"),
    ],
)
def test_reported_errors_keep_their_kind_and_drop_paths(error, reported) -> None:
    assert migration.describe(error) == reported
