# Modified by the Gradus project, 2026.
"""Manager handling of linked KBs (``type: linked`` engine-index pointers).

A linked KB mounts a pre-built index in place: no on-disk folder under
``base_dir``, read-only, and — critically — deleting it must never touch the
user's external files. The index is queried via its bound ``rag_provider``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.knowledge.manager import KnowledgeBaseManager
from tests._support.library_seed import seed_library


def _external_index(tmp_path: Path, library_search) -> Path:
    """Create an external library through the real search service."""
    ext = tmp_path / "external_kb"
    seed_library(ext, library_search.fresh_label(), {"notes.txt": "Synthetic linked passage."})
    return ext


@pytest.mark.parametrize("kind", ["unknown_external", "retired_pointer", "book"])
def test_unknown_record_cannot_read_or_delete_same_named_local_files(tmp_path, kind):
    manager = KnowledgeBaseManager(base_dir=tmp_path / "kbs")
    local = manager.base_dir / "pointer"
    (local / "raw").mkdir(parents=True)
    secret = local / "raw" / "private.txt"
    secret.write_text("Unrelated local document.")
    manager.config["knowledge_bases"]["pointer"] = {
        "type": kind,
        "external_path": str(local),
        "status": "ready",
    }
    manager._save_config()

    assert "pointer" in manager.list_knowledge_bases()
    with pytest.raises(ValueError, match="Unsupported knowledge base type"):
        manager.get_knowledge_base_path("pointer")
    info = manager.get_info("pointer")
    assert info["status"] == "error"
    assert info["statistics"]["raw_documents"] == 0
    assert info["statistics"]["rag_initialized"] is False
    assert manager.delete_knowledge_base("pointer", confirm=True)
    assert secret.read_text() == "Unrelated local document."
    assert "pointer" not in manager._load_config()["knowledge_bases"]


def test_register_linked_kb_writes_pointer(tmp_path: Path, library_search) -> None:
    ext = _external_index(tmp_path, library_search)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))

    entry = manager.register_linked_kb("Linked", str(ext), "library_search", stats={"doc_count": 5})

    assert entry["type"] == "linked"
    assert entry["rag_provider"] == "library_search"
    assert Path(entry["external_path"]) == ext.resolve()
    assert entry["status"] == "ready"
    assert entry["last_indexed_count"] == 5
    # No KB folder is created under base_dir.
    assert not (manager.base_dir / "Linked").exists()


def test_register_linked_kb_rejects_missing_folder(tmp_path: Path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    with pytest.raises(ValueError):
        manager.register_linked_kb("X", str(tmp_path / "nope"), "library_search")


def test_register_linked_kb_rejects_name_clash(tmp_path: Path, library_search) -> None:
    ext = _external_index(tmp_path, library_search)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    manager.register_linked_kb("Dup", str(ext), "library_search")
    with pytest.raises(ValueError):
        manager.register_linked_kb("Dup", str(ext), "library_search")


def test_delete_linked_kb_preserves_external_folder(tmp_path: Path, library_search) -> None:
    ext = _external_index(tmp_path, library_search)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    manager.register_linked_kb("Linked", str(ext), "library_search")

    assert manager.delete_knowledge_base("Linked", confirm=True) is True

    # The pointer entry is gone, but the user's external index is untouched.
    assert "Linked" not in manager.list_knowledge_bases()
    assert (ext / "raw" / "notes.txt").exists()
    assert (ext / "metadata.json").exists()


def test_linked_entry_survives_orphan_prune(tmp_path: Path, library_search) -> None:
    ext = _external_index(tmp_path, library_search)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    manager.register_linked_kb("Linked", str(ext), "library_search")

    # No ``kbs/Linked`` directory exists, yet the pointer must not be pruned.
    assert "Linked" in manager.list_knowledge_bases()


def test_get_metadata_surfaces_external_path_and_provider(tmp_path: Path, library_search) -> None:
    ext = _external_index(tmp_path, library_search)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    manager.register_linked_kb("Linked", str(ext), "library_search")

    meta = manager.get_metadata("Linked")
    assert meta["type"] == "linked"
    assert Path(meta["external_path"]) == ext.resolve()
    assert meta["rag_provider"] == "library_search"


def test_reconcile_skips_linked_entry(tmp_path: Path, library_search) -> None:
    ext = _external_index(tmp_path, library_search)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    manager.register_linked_kb("Linked", str(ext), "library_search")

    # A fresh load runs the reconcile path; the linked pointer stays intact and
    # is never flagged for reindex.
    reloaded = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))
    entry = reloaded.config["knowledge_bases"]["Linked"]
    assert entry["type"] == "linked"
    assert entry.get("needs_reindex") is not True
    assert "index_versions" not in entry
