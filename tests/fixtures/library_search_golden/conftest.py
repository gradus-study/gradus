"""Import frozen legacy libraries before the service's single startup preload."""

import base64
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import UUID, uuid5

import numpy as np

from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

HERE = Path(__file__).parent
_IMPORT_NAMESPACE = UUID("a7d95ea5-8c12-5ae8-a4bc-8fe4b5b6a79c")


def prepare_library(base: Path, label: str, corpus: dict) -> Path:
    """Restore the synthetic legacy export without writing service-owned tables."""
    directory = base / label / "version-1"
    directory.mkdir(parents=True)
    raw = directory.parent / "raw"
    raw.mkdir()
    keys = list(dict.fromkeys(row["document_key"] for row in corpus["chunks"]))
    (directory.parent / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_label": label,
                "library_search_documents": {
                    key: {
                        "document_id": str(
                            uuid5(
                                _IMPORT_NAMESPACE,
                                f"gradus-library-import-v1\0{label}\0document\0{key}",
                            )
                        ),
                        "path": key,
                    }
                    for key in keys
                },
            }
        ),
        encoding="utf-8",
    )
    for key in keys:
        (raw / key).write_bytes(b"synthetic")
    connection = storage.LocatorSchema.define(
        sqlite3.connect(storage.database_path(directory))
    )
    try:
        columns = [name for name in corpus["chunks"][0] if name != "public_chunk_id"]
        connection.executemany(
            f"INSERT INTO chunks ({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            [[row[name] for name in columns] for row in corpus["chunks"]],
        )
        connection.executemany(
            "INSERT INTO chunks_fts(rowid, search_text, document_key) VALUES (?, ?, ?)",
            corpus["fts"],
        )
        connection.commit()
    finally:
        connection.close()
    storage.write_meta(directory)
    (directory.parent / "doc_meta.json").write_text(
        json.dumps(
            {
                key: {
                    "discipline": "physics" if key == "botany.pdf" else "math",
                    "tags": ["preferred"] if key == "geometry.pdf" else [],
                }
                for key in keys
            }
        ),
        encoding="utf-8",
    )
    if "vectors" in corpus:
        with closing(sqlite3.connect(storage.database_path(directory))) as connection:
            connection.execute(
                "INSERT INTO visual_blocks(asset_id, document_key, source_digest, parser_signature, "
                "file_name, block_id, block_order, kind, page_index, page, caption, page_context, "
                "bbox_json, figure_label_display, image_sha256, mime_type, size) "
                "VALUES ('asset10', 'geometry.pdf', ?, 't', 'geometry.pdf', 'b10', 1, 'image', "
                "10, 11, '', '', NULL, NULL, ?, 'image/png', 1)",
                ("c" * 64, "f" * 64),
            )
            connection.execute(
                "INSERT INTO visual_labels VALUES "
                "('geometry.pdf', ?, 'asset10', 'b10', 'figure', '2-1', '图 2-1', 0)",
                ("c" * 64,),
            )
            if any(row["document_key"] == "geometry.pdf" for row in corpus["chunks"]):
                figure_golden = json.loads(
                    (HERE / "figure_locator.json").read_text(encoding="utf-8")
                )
                target_id = figure_golden["sources"][0]["chunk_id"]
                target = next(
                    row for row in corpus["chunks"] if row["public_chunk_id"] == target_id
                )
                for block_id in json.loads(target["block_ids"]):
                    connection.execute(
                        """INSERT INTO visual_blocks(
                               asset_id, document_key, source_digest, parser_signature, file_name,
                               block_id, block_order, kind, page_index, page, caption,
                               page_context, bbox_json, figure_label_display, image_sha256,
                               mime_type, size
                           ) VALUES (?, ?, ?, 'synthetic-parser', ?, ?, 1, 'image', ?, ?, '',
                                     '', NULL, NULL, ?, 'image/png', 1)""",
                        (
                            "synthetic-search-figure",
                            target["document_key"],
                            target["source_digest"],
                            target["file_name"],
                            block_id,
                            target["page_index"],
                            target["page"],
                            "a" * 64,
                        ),
                    )
            connection.commit()
    return directory


def export_vectors(directory: Path, corpus: dict) -> None:
    """Restore the format-2 arrays expected by the migration command."""
    vectors = corpus.get("vectors")
    if vectors:
        arrays = {
            name: np.frombuffer(base64.b64decode(value["bytes"]), dtype=value["dtype"]).reshape(
                value["shape"]
            )
            for name, value in vectors.items()
        }
    else:
        arrays = {
            "codes": np.empty((0, 1024), dtype=np.uint8),
            "ids": np.empty(0, dtype=np.int64),
            "parameters": np.zeros((2, 1024), dtype=np.float32),
            "centroid": np.zeros(1024, dtype=np.float32),
            "list_order": np.empty(0, dtype=np.int64),
        }
    manifest = {
        "format": 2,
        "quantizer": "QT_8bit",
        "by_residual": True,
        "dimensions": 1024,
        "count": len(arrays["ids"]),
        "model": "synthetic",
    }
    for name, array in arrays.items():
        manifest[name] = name + ".npy"
        np.save(directory / manifest[name], array, allow_pickle=False)
    digest = hashlib.sha256()
    for row in corpus["chunks"]:
        digest.update(
            json.dumps(
                [
                    row[name]
                    for name in (
                        "id",
                        "document_key",
                        "source_digest",
                        "page_index",
                        "section",
                        "locator_kind",
                        "content",
                    )
                ]
            ).encode()
        )
        digest.update(b"\n")
    manifest["fingerprint"] = digest.hexdigest()
    (directory / "bge_m3.numpy.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def pytest_library_search_seed(service):
    corpus = json.loads((HERE / "corpus.json").read_text(encoding="utf-8"))
    configuration = {}
    for path in sorted(HERE.glob("*.json")):
        if path.stem == "corpus":
            continue
        golden = json.loads(path.read_text(encoding="utf-8"))
        kind = golden["request"]["library"]
        if kind == "attachment":
            continue
        for check in ("plan", "output"):
            name = f"{path.stem}-{check}"
            label = service.fresh_label()
            version = prepare_library(service.root / name, label, corpus[kind])
            export_vectors(version, corpus[kind])
            service.seed(version, label=label)
            vector_ids = set()
            if corpus[kind].get("vectors"):
                vector_ids = set(
                    int(value)
                    for value in np.frombuffer(
                        base64.b64decode(corpus[kind]["vectors"]["ids"]["bytes"]),
                        dtype=corpus[kind]["vectors"]["ids"]["dtype"],
                    )
                )
            expected_enabled = {
                str(
                    uuid5(
                        _IMPORT_NAMESPACE,
                        f"gradus-library-import-v1\0{label}\0document\0{row['document_key']}",
                    )
                )
                for row in corpus[kind]["chunks"]
                if int(row["id"]) in vector_ids
            }
            with closing(
                sqlite3.connect(version / storage.database_path(version).name)
            ) as connection:
                actual_enabled = {
                    document_key
                    for document_key, enabled in connection.execute(
                        "SELECT document_key, vector_enabled FROM library_documents"
                    )
                    if enabled
                }
            assert actual_enabled == expected_enabled
            configuration[name] = label
            (version.parents[1] / "kb_config.json").write_text(
                json.dumps(
                    {
                        "knowledge_bases": {
                            label: {
                                "purpose": "textbook",
                                "rag_provider": "library_search",
                                "tag_weights": {"preferred": 1.3},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
    read_corpus = deepcopy(corpus["shared"])
    next_id = max(int(row["id"]) for row in read_corpus["chunks"]) + 1
    for page_index, text in enumerate(
        (
            "1. Synthetic exercise asks for a short proof.",
            "2. Synthetic exercise asks for a short explanation.",
        )
    ):
        row = dict(read_corpus["chunks"][0])
        row.update(
            {
                "id": next_id,
                "document_key": "exercise-synthetic.pdf",
                "source_digest": "e" * 64,
                "file_name": "exercise-synthetic.pdf",
                "page_index": page_index,
                "page": page_index + 1,
                "page_label": str(page_index + 1),
                "section": "Chapter 1 exercises",
                "locator_kind": "page",
                "content": text,
                "block_ids": "[]",
                "reference_text": "",
                "public_chunk_id": "",
            }
        )
        read_corpus["chunks"].append(row)
        read_corpus["fts"].append((next_id, text, "exercise-synthetic.pdf"))
        next_id += 1
    read_label = "backend-reads"
    read_version = prepare_library(service.root / "backend-reads", read_label, read_corpus)
    connection = sqlite3.connect(storage.database_path(read_version))
    try:
        connection.execute(
            """INSERT INTO visual_blocks(
                   asset_id, document_key, source_digest, parser_signature, file_name,
                   block_id, block_order, kind, page_index, page, caption, page_context,
                   bbox_json, figure_label_display, image_sha256, mime_type, size
               ) VALUES (
                   'read-figure', 'exercise-synthetic.pdf', ?, 'synthetic-parser',
                   'exercise-synthetic.pdf', 'exercise-block', 1, 'image', 0, 1,
                   'Figure 2-1', 'Synthetic figure context', '[0,0,20,20]',
                   'Figure 2-1', 'synthetic-image-hash', 'image/png', 20
               )""",
            ("e" * 64,),
        )
        connection.execute(
            "INSERT INTO visual_labels VALUES "
            "('exercise-synthetic.pdf', ?, 'read-figure', 'exercise-block', "
            "'figure', '2-1', 'Figure 2-1', 0)",
            ("e" * 64,),
        )
        connection.commit()
    finally:
        connection.close()
    export_vectors(read_version, read_corpus)
    service.seed(read_version, label=read_label)
    configuration["backend-reads"] = read_label
    (service.root / "scenarios.json").write_text(json.dumps(configuration), encoding="utf-8")
