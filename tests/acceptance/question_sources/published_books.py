"""A synthetic book whose record went through the real BOOK-META pipeline, for the source editor's gates.

The page bound the registration form offers comes from a published ``bib``, so a gate that hand-writes one
proves nothing about production. ``publish_book`` runs the actual path instead: candidate extraction measures
the file's length, the merge carries it, and publish writes it into ``doc_meta.json``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def publish_book(kb_root: Path, kb: str, document_key: str, *, pages: int) -> dict[str, Any]:
    """Publish one book's record and return the ``bib`` that reached ``doc_meta.json``.

    ``pages`` is the number of pages the file has; the extraction sees that many pages of synthetic text.
    """
    from deeptutor.services.rag.book_meta import extract_candidates
    from deeptutor.services.rag.book_meta_merge import merge_document
    from deeptutor.services.rag.book_meta_publish import match_documents, publish

    name = document_key.rsplit("/", 1)[-1]
    sha = "c" * 64
    refs = [{"kb": kb, "file_id": "synth-file-1", "filename": name}]
    candidate = extract_candidates(kind="book", raw_name=name, text_pages=["SYNTH page text"] * pages)
    candidate.update({"kind": "book", "kb": kb, "source_path": f"raw/{document_key}", "sha256": sha})
    merged = merge_document(candidate)

    entry = {"upload_refs": refs, "source_kind": "book", "tags": []}
    plan = [{"kb": kb, "sha256": sha, "source_path": f"raw/{document_key}", "raw_name": name, "upload_refs": refs}]
    path = kb_root / kb / "doc_meta.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[document_key] = entry
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    matches, unmatched = match_documents([merged], plan, {kb: {document_key: entry}})
    assert not unmatched, f"the synthetic book did not match its own entry: {unmatched}"
    assert publish(kb_root, matches)["written"] == 1
    return json.loads(path.read_text(encoding="utf-8"))[document_key]["bib"]
