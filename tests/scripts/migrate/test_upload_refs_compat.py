"""The KB build tool reads plans and doc_meta written before the ``owui_refs`` -> ``upload_refs`` rename."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from scripts.migrate import build_kbs

from .test_build_kbs import _build, _doc, _kb_base, _plan, _two_md

OLD = "owui_refs"
NEW = "upload_refs"

# build_kbs._fingerprint of KB below, with the refs hashed under the old key.
# Pinned: a KB built before the rename must not be rebuilt.
PINNED_FINGERPRINT = "f0397e0494f255fc3a0511b1f80ed16dca613273cd982d51824830bb60fec760"


def _kb(key):
    refs_a = [{"kb": "KB-X", "file_id": "id-a", "filename": "a.md"}, {"kb": "KB-Y", "file_id": "id-a2", "filename": "a2.md"}]
    refs_b = [{"kb": "KB-X", "file_id": "id-b", "filename": "b.md"}]
    return {
        "display_name": "papers_a", "purpose": "literature", "tag_weights": {"笔记": 0.7},
        "documents": [
            {"raw_name": "b.md", "sha256": "b" * 64, "kind": "md", "tags": [], "discipline": "medicine",
             "source_kind": "note", key: refs_b, "source_path": "owui_uploads/fb_b.md"},
            {"raw_name": "a.md", "sha256": "a" * 64, "kind": "md", "tags": ["笔记"], "discipline": "medicine",
             "source_kind": "note", key: refs_a, "source_path": "owui_uploads/fa_a.md"},
        ],
    }


def test_fingerprint_is_pinned_and_independent_of_the_refs_key():
    assert build_kbs._fingerprint(_kb(OLD)) == PINNED_FINGERPRINT
    assert build_kbs._fingerprint(_kb(NEW)) == PINNED_FINGERPRINT


def _as_legacy(docs):
    return [{**{k: v for k, v in d.items() if k != NEW}, OLD: d[NEW]} for d in docs]


def test_legacy_doc_meta_is_no_drift_and_no_rebuild(tmp_path):
    docs = _two_md(tmp_path)
    assert _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]["status"] == "built"
    meta_path = _kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert all(NEW in e and OLD not in e for e in meta.values())
    # the same doc_meta as an older build wrote it: only the old key
    meta_path.write_text(json.dumps({k: {**{a: b for a, b in e.items() if a != NEW}, OLD: e[NEW]} for k, e in meta.items()}))
    entry = _build(tmp_path, _plan(tmp_path, docs))["kbs"]["kb_papers_a"]
    assert entry["status"] == "unchanged" and not entry.get("drift")
    # a plan file written before the rename describes the same KB
    entry = _build(tmp_path, _plan(tmp_path, _as_legacy(docs)))["kbs"]["kb_papers_a"]
    assert entry["status"] == "unchanged"
    assert OLD in json.loads(meta_path.read_text(encoding="utf-8"))["a.md"]  # an unchanged KB is not rewritten


def test_without_bib_normalizes_both_spellings():
    meta = {"a": {"owui_refs": [{"file_id": "1"}], "bib": {"t": 1}}, "b": {"upload_refs": [{"file_id": "1"}]}}
    assert build_kbs._without_bib(meta) == {"a": {"upload_refs": [{"file_id": "1"}]}, "b": {"upload_refs": [{"file_id": "1"}]}}


def test_a_plan_mixing_old_and_new_keys_builds_with_new_keys_only(tmp_path):
    docs = _two_md(tmp_path)
    mixed = [_as_legacy(docs[:1])[0], docs[1]]
    assert _build(tmp_path, _plan(tmp_path, mixed))["kbs"]["kb_papers_a"]["status"] == "built"
    meta = json.loads((_kb_base(tmp_path) / "kb_papers_a" / "doc_meta.json").read_text(encoding="utf-8"))
    assert all(NEW in e and OLD not in e for e in meta.values())
    assert [r["file_id"] for r in meta["a.md"][NEW]] == ["id-a.md"]
