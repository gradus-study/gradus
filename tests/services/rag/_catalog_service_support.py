"""Helpers for exercising book catalogs written through the search service."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from deeptutor.knowledge.document_registry import document_id_for_path


def document_id(library: Any, file_name: str) -> str:
    return document_id_for_path(library.folder / "metadata.json", file_name)


def maybe_document_id(library: Any, file_name: str) -> str | None:
    try:
        return document_id(library, file_name)
    except KeyError:
        return None


def catalog_dir(library: Any) -> Path:
    return library.folder / ".library_search_service"


def tree_file(library: Any) -> Path:
    return catalog_dir(library) / "p1b11d_tree_catalog.json"


def catalogs(library: Any) -> dict[str, Path]:
    result: dict[str, Path] = {}
    for path in catalog_dir(library).glob("p1b11d_document_catalog_*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        result[str(payload["document"]["file_name"])] = path
    return result


def edit_tree(library: Any, file_name: str, **fields: Any) -> None:
    path = tree_file(library)
    payload = json.loads(path.read_text(encoding="utf-8"))
    [record] = [
        item
        for item in payload["documents"]
        if item["document_key"] == document_id(library, file_name)
    ]
    record.update(fields)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def rename_catalog_section(path: Path, title: str) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["sections"][0]["title"] = title
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
