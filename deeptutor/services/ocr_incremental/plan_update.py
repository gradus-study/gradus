"""``kb_plan.json`` update for incremental documents.

Pure: ``append_documents`` returns a new plan.  ``write_plan`` writes deterministic JSON so
the same plan always gives the same bytes; ``build_kbs._unexpected_raw`` then accepts the
new raw files.  The build-state fingerprint is not touched (a later ``build_kbs`` reports the
KB as drifted until it is rebuilt).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import uuid

DOC_FIELDS = ("raw_name", "sha256", "kind", "source_path", "tags", "discipline", "source_kind", "upload_refs")


def append_documents(plan: dict, kb_id: str, docs: list[dict]) -> dict:
    new_plan = copy.deepcopy(plan)
    try:
        kb = new_plan["kbs"][kb_id]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"kb_plan has no KB {kb_id!r}") from exc
    documents = list(kb.get("documents") or [])
    names = {d.get("raw_name") for d in documents}
    shas = {d.get("sha256") for d in documents}
    for doc in docs:
        missing = [k for k in DOC_FIELDS if k not in doc]
        if missing:
            raise ValueError(f"document {doc.get('raw_name')!r} lacks {missing}")
        if doc["raw_name"] in names:
            raise ValueError(f"duplicate raw_name {doc['raw_name']!r} in {kb_id}")
        if doc["sha256"] in shas:
            raise ValueError(f"duplicate sha256 {doc['sha256']} in {kb_id}")
        names.add(doc["raw_name"])
        shas.add(doc["sha256"])
        documents.append(copy.deepcopy(doc))
    kb["documents"] = sorted(documents, key=lambda d: d["raw_name"])
    return new_plan


def remove_documents(plan: dict, kb_id: str, raw_names: list[str]) -> dict:
    """A new plan without the named documents of ``kb_id`` (a replaced file)."""
    new_plan = copy.deepcopy(plan)
    try:
        kb = new_plan["kbs"][kb_id]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"kb_plan has no KB {kb_id!r}") from exc
    drop = set(raw_names)
    kb["documents"] = [d for d in (kb.get("documents") or []) if d.get("raw_name") not in drop]
    return new_plan


def plan_bytes(plan: dict) -> bytes:
    return (json.dumps(plan, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def write_plan(path: Path, plan: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(plan_bytes(plan))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
