# Modified by the Gradus project, 2026.
"""Tests for KnowledgeBaseConfigService provider config + legacy migration."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.config.knowledge_base_config import (
    KnowledgeBaseConfigService,
)


def _write_kb_config(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


@pytest.fixture
def fresh_service(tmp_path: Path) -> KnowledgeBaseConfigService:
    """A KBConfigService bound to a tmp config path, bypassing the singleton."""
    return KnowledgeBaseConfigService(config_path=tmp_path / "kb_config.json")


class TestProviderApi:
    def test_set_rag_provider_preserves_known_engine(self, fresh_service) -> None:
        fresh_service.set_rag_provider("kb-1", "library_search")
        cfg = fresh_service.get_kb_config("kb-1")
        assert cfg["rag_provider"] == "library_search"

    def test_set_rag_provider_coerces_unknown_to_library_search(self, fresh_service) -> None:
        fresh_service.set_rag_provider("kb-2", "totally-unknown")
        cfg = fresh_service.get_kb_config("kb-2")
        assert cfg["rag_provider"] == "library_search"

    def test_get_kb_config_normalizes_retired_provider_field(self, fresh_service) -> None:
        _write_kb_config(
            fresh_service.config_path,
            {
                "knowledge_bases": {
                    "kb-3": {"path": "kb-3", "rag_provider": "pageindex"},
                }
            },
        )
        cfg = fresh_service.get_kb_config("kb-3")
        assert cfg["rag_provider"] == "library_search"

    def test_get_kb_config_coerces_removed_provider_field(self, fresh_service) -> None:
        _write_kb_config(
            fresh_service.config_path,
            {
                "knowledge_bases": {
                    "kb-4": {"path": "kb-4", "rag_provider": "raganything"},
                }
            },
        )
        cfg = fresh_service.get_kb_config("kb-4")
        assert cfg["rag_provider"] == "library_search"

    def test_provider_mode_roundtrip(self, fresh_service) -> None:
        assert fresh_service.get_provider_mode("other_engine") == ""
        fresh_service.set_provider_mode("other_engine", "mix")
        assert fresh_service.get_provider_mode("other_engine") == "mix"
        # Per-engine: setting one doesn't touch another.
        fresh_service.set_provider_mode("library_search", "hybrid")
        assert fresh_service.get_provider_mode("other_engine") == "mix"
        assert fresh_service.get_provider_mode("library_search") == "hybrid"


class TestPayloadNormalizationOnLoad:
    def test_legacy_provider_in_file_is_rewritten_and_marks_reindex(self, tmp_path: Path) -> None:
        config_path = tmp_path / "kb_config.json"
        _write_kb_config(
            config_path,
            {
                "defaults": {"rag_provider": "raganything", "search_mode": "hybrid"},
                "knowledge_bases": {
                    "old-kb": {"path": "old-kb", "rag_provider": "raganything"},
                },
            },
        )

        service = KnowledgeBaseConfigService(config_path=config_path)
        kb = service.get_all_configs()["knowledge_bases"]["old-kb"]
        assert kb["rag_provider"] == "library_search"
        assert kb["needs_reindex"] is True

        defaults = service.get_all_configs()["defaults"]
        assert defaults["rag_provider"] == "library_search"

    def test_existing_library_search_kb_is_left_alone(self, tmp_path: Path) -> None:
        config_path = tmp_path / "kb_config.json"
        _write_kb_config(
            config_path,
            {
                "defaults": {"rag_provider": "library_search"},
                "knowledge_bases": {
                    "fresh-kb": {"path": "fresh-kb", "rag_provider": "library_search"},
                },
            },
        )

        service = KnowledgeBaseConfigService(config_path=config_path)
        kb = service.get_all_configs()["knowledge_bases"]["fresh-kb"]
        assert kb["rag_provider"] == "library_search"
        assert kb.get("needs_reindex", False) is False

    def test_unknown_typed_record_stays_external_without_provider_restore(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / "kb_config.json"
        _write_kb_config(
            config_path,
            {
                "defaults": {"rag_provider": "library_search"},
                "knowledge_bases": {
                    "old-external": {
                        "path": "old-external",
                        "type": "retired_external",
                    }
                },
            },
        )

        service = KnowledgeBaseConfigService(config_path=config_path)
        raw = service.get_all_configs()["knowledge_bases"]["old-external"]
        merged = service.get_kb_config("old-external")

        assert raw["type"] == "retired_external"
        assert "rag_provider" not in raw
        assert "needs_reindex" not in raw
        assert merged["type"] == "retired_external"
        assert "rag_provider" not in merged

    def test_linked_record_preserves_core_provider(self, tmp_path: Path) -> None:
        config_path = tmp_path / "kb_config.json"
        _write_kb_config(
            config_path,
            {
                "defaults": {"rag_provider": "library_search"},
                "knowledge_bases": {
                    "linked": {
                        "path": "linked",
                        "type": "linked",
                        "external_path": "/srv/core/index",
                        "rag_provider": "library_search",
                    }
                },
            },
        )

        service = KnowledgeBaseConfigService(config_path=config_path)
        raw = service.get_all_configs()["knowledge_bases"]["linked"]
        merged = service.get_kb_config("linked")

        assert raw["external_path"] == "/srv/core/index"
        assert raw["rag_provider"] == "library_search"
        assert merged["external_path"] == "/srv/core/index"
        assert merged["rag_provider"] == "library_search"

    def test_existing_known_nondefault_kb_is_left_alone(self, tmp_path: Path) -> None:
        config_path = tmp_path / "kb_config.json"
        _write_kb_config(
            config_path,
            {
                "defaults": {"rag_provider": "library_search"},
                "knowledge_bases": {
                    "fts-kb": {"path": "fts-kb", "rag_provider": "library_search"},
                },
            },
        )

        service = KnowledgeBaseConfigService(config_path=config_path)
        kb = service.get_all_configs()["knowledge_bases"]["fts-kb"]
        assert kb["rag_provider"] == "library_search"
        assert kb.get("needs_reindex", False) is False

    def test_modern_storage_dir_does_not_trigger_reindex(
        self, tmp_path: Path, library_search
    ) -> None:
        from tests._support.library_seed import seed_library

        config_path = tmp_path / "kb_config.json"
        kb_dir = tmp_path / "modern-kb"
        seed_library(
            kb_dir,
            library_search.fresh_label(),
            {"notes.txt": "Synthetic ready library content."},
        )
        _write_kb_config(
            config_path,
            {
                "knowledge_bases": {
                    "modern-kb": {"path": "modern-kb", "rag_provider": "library_search"},
                },
            },
        )

        service = KnowledgeBaseConfigService(config_path=config_path)
        kb = service.get_all_configs()["knowledge_bases"]["modern-kb"]
        assert kb.get("needs_reindex", False) is False


class TestPersistence:
    def test_set_kb_config_normalizes_on_save(self, tmp_path: Path) -> None:
        config_path = tmp_path / "kb_config.json"
        service = KnowledgeBaseConfigService(config_path=config_path)
        service.set_kb_config("new-kb", {"rag_provider": "raganything", "description": "x"})

        on_disk = json.loads(config_path.read_text(encoding="utf-8"))
        assert on_disk["knowledge_bases"]["new-kb"]["rag_provider"] == "library_search"
        assert on_disk["knowledge_bases"]["new-kb"]["description"] == "x"

    def test_set_kb_config_normalizes_retired_provider_on_save(self, tmp_path: Path) -> None:
        config_path = tmp_path / "kb_config.json"
        service = KnowledgeBaseConfigService(config_path=config_path)
        service.set_kb_config("new-kb", {"rag_provider": "pageindex"})

        on_disk = json.loads(config_path.read_text(encoding="utf-8"))
        assert on_disk["knowledge_bases"]["new-kb"]["rag_provider"] == "library_search"

    def test_set_kb_config_does_not_resurrect_externally_removed_kbs(self, tmp_path: Path) -> None:
        """Regression: the service used to cache ``self._config`` at construction
        and ``_save()`` wrote that snapshot back wholesale. If
        ``KnowledgeBaseManager`` pruned an orphan KB from disk in between, the
        next ``set_kb_config`` call would resurrect it. Fix: refresh from disk
        before any write so the two writers share a consistent view.
        """
        config_path = tmp_path / "kb_config.json"
        _write_kb_config(
            config_path,
            {
                "defaults": {"rag_provider": "library_search"},
                "knowledge_bases": {
                    "orphan": {"path": "orphan", "rag_provider": "library_search"},
                    "kept": {"path": "kept", "rag_provider": "library_search"},
                },
            },
        )
        service = KnowledgeBaseConfigService(config_path=config_path)

        # External writer (e.g. KnowledgeBaseManager) prunes the orphan entry.
        external = json.loads(config_path.read_text(encoding="utf-8"))
        del external["knowledge_bases"]["orphan"]
        config_path.write_text(json.dumps(external), encoding="utf-8")

        # Service writes an unrelated update. The orphan must NOT come back.
        service.set_kb_config("kept", {"description": "still here"})

        on_disk = json.loads(config_path.read_text(encoding="utf-8"))
        assert "orphan" not in on_disk["knowledge_bases"]
        assert on_disk["knowledge_bases"]["kept"]["description"] == "still here"

    def test_search_mode_is_preserved(self, fresh_service) -> None:
        fresh_service.set_kb_config("kb", {"search_mode": "naive"})
        assert fresh_service.get_kb_config("kb")["search_mode"] == "naive"

    def test_set_default_kb(self, fresh_service) -> None:
        fresh_service.set_default_kb("primary")
        assert fresh_service.get_default_kb() == "primary"
        fresh_service.set_default_kb(None)
        assert fresh_service.get_default_kb() is None


@pytest.mark.parametrize("entry", [{"rag_provider": "retired_engine"}, {}])
def test_unknown_or_unlabelled_kb_uses_library_search(tmp_path: Path, entry: dict) -> None:
    config_path = tmp_path / "kb_config.json"
    _write_kb_config(config_path, {"knowledge_bases": {"kb": {"path": "kb", **entry}}})
    service = KnowledgeBaseConfigService(config_path=config_path)
    config = service.get_kb_config("kb")
    assert config["rag_provider"] == "library_search"
    assert bool(config.get("needs_reindex")) is bool(entry)
