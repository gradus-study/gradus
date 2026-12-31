"""Synthetic format-2 exports for tests of on-disk library migrations."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

import numpy as np


def write_dense_export(version: Path, *, model: str = "synthetic") -> None:
    """Write unit-vector SQ8 artifacts without invoking an index builder or a model."""
    database = version / "fulltext_index.sqlite3"
    # Read-only WAL readers leave sidecars, as the legacy export tool did.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            "SELECT id, document_key, source_digest, page_index, section, locator_kind, content "
            "FROM chunks ORDER BY id"
        ).fetchall()
    digest = hashlib.sha256()
    codes = np.zeros((len(rows), 1024), dtype=np.uint8)
    for index, row in enumerate(rows):
        digest.update(json.dumps(list(row)).encode())
        digest.update(b"\n")
        codes[index, int(row[-1].rsplit(" ", 1)[1])] = 255
    manifest = {
        "format": 2,
        "quantizer": "QT_8bit",
        "by_residual": True,
        "dimensions": 1024,
        "model": model,
        "count": len(rows),
        "fingerprint": digest.hexdigest(),
    }
    for key, array in {
        "codes": codes,
        "ids": np.array([row[0] for row in rows], dtype=np.int64),
        "parameters": np.array([[0] * 1024, [1] * 1024], dtype=np.float32),
        "centroid": np.zeros(1024, dtype=np.float32),
    }.items():
        manifest[key] = f"{key}.npy"
        np.save(version / manifest[key], array, allow_pickle=False)
    (version / "bge_m3.numpy.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
