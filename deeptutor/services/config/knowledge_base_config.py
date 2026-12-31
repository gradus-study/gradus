# Modified by the Gradus project, 2026.
from __future__ import annotations

from functools import wraps
import json
import logging
from pathlib import Path
from typing import Any

from deeptutor.knowledge.kb_types import is_connected_kb
from deeptutor.runtime.home import get_runtime_data_root
from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag.factory import (
    DEFAULT_PROVIDER,
    KNOWN_PROVIDERS,
    normalize_provider_name,
)

logger = logging.getLogger(__name__)

# Legacy fallback only — frozen at admin scope at import time. Production code
# must enter through ``get_kb_config_service()`` (not used directly here, see
# ``deeptutor/services/config/__init__.py``) which resolves the path lazily.
DEFAULT_CONFIG_PATH = get_runtime_data_root() / "knowledge_bases" / "kb_config.json"


def _default_payload() -> dict[str, Any]:
    return {
        "defaults": {
            "default_kb": None,
            "rag_provider": DEFAULT_PROVIDER,
            "search_mode": "hybrid",
            # Per-engine default retrieval mode, set from the engine cards
            # (e.g. {"library_search": "hybrid"}). A KB's own
            # ``search_mode`` still wins; this is the fallback for that engine.
            "provider_modes": {},
        },
        "knowledge_bases": {},
    }


def _config_write(method):
    """Run a setter on a fresh read, holding the catalog lock until it is saved.

    Atomic replacement alone cannot protect a stale whole-catalog snapshot, so
    every writer of ``kb_config.json`` (this service and ``KnowledgeBaseManager``)
    shares one thread/process lock across its read-modify-write.
    """

    @wraps(method)
    def locked(self, *args, **kwargs):
        with shared_path_lock(self.config_path):
            config = self._read_for_write()
            changed = method(self, config, *args, **kwargs)
            if changed is not False:
                self._save(config)

    return locked


class KnowledgeBaseConfigService:
    _instances: dict[str, "KnowledgeBaseConfigService"] = {}

    def __init__(self, config_path: Path | None = None):
        self.config_path = config_path or DEFAULT_CONFIG_PATH

    @classmethod
    def get_instance(cls, config_path: Path | None = None) -> "KnowledgeBaseConfigService":
        resolved = (
            config_path or get_path_service().get_knowledge_bases_root() / "kb_config.json"
        ).resolve()
        key = str(resolved)
        if key not in cls._instances:
            cls._instances[key] = cls(resolved)
        return cls._instances[key]

    def _load_config(self, *, strict: bool = False) -> dict[str, Any]:
        """Read a fresh copy; ``strict`` raises instead of falling back to defaults.

        A writer must never replace an unreadable catalog with the empty default.
        """
        payload = _default_payload()
        if self.config_path.exists():
            try:
                with open(self.config_path, "r", encoding="utf-8") as handle:
                    loaded = json.load(handle) or {}
                if not isinstance(loaded, dict) or not isinstance(
                    loaded.get("knowledge_bases", {}), dict
                ):
                    raise ValueError("invalid knowledge catalog")
                payload.update({k: v for k, v in loaded.items() if k != "defaults"})
                payload["defaults"].update(loaded.get("defaults", {}))
            except Exception as exc:
                if strict:
                    raise
                logger.warning(f"Failed to load KB config: {exc}")
        payload.setdefault("knowledge_bases", {})
        payload.setdefault("defaults", _default_payload()["defaults"])
        payload = self._normalize_payload(payload)
        return payload

    def _normalize_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        defaults = payload.setdefault("defaults", _default_payload()["defaults"])
        defaults["rag_provider"] = normalize_provider_name(defaults.get("rag_provider"))

        knowledge_bases = payload.setdefault("knowledge_bases", {})
        for kb_name, config in knowledge_bases.items():
            if not isinstance(config, dict):
                continue

            # Typed records are pointers owned outside the managed-library
            # lifecycle. In particular, an unknown legacy type must remain
            # external/unavailable rather than being turned back into a
            # provider-backed local KB. ``linked`` is the supported exception,
            # and its provider/core fields must remain untouched.
            if is_connected_kb(config):
                continue

            raw_provider = config.get("rag_provider")
            config["rag_provider"] = normalize_provider_name(raw_provider)

            # A KB indexed with an engine that no longer exists collapses to the
            # default and must be rebuilt.
            if (
                isinstance(raw_provider, str)
                and raw_provider.strip()
                and raw_provider.strip().lower() not in KNOWN_PROVIDERS
            ):
                config["needs_reindex"] = True

        return payload

    def _save(self, config: dict[str, Any]) -> None:
        atomic_write_json(self.config_path, self._normalize_payload(config), durable=True)

    def _read_for_write(self) -> dict[str, Any]:
        """The catalog as it is on disk now; callers hold the shared lock.

        Re-reading inside the lock picks up every change by another writer
        (``KnowledgeBaseManager`` pruning or registration, another worker's
        setter) instead of rewriting the file from an older snapshot.
        """
        return self._load_config(strict=True)

    @staticmethod
    def _ensure_kb(config: dict[str, Any], kb_name: str) -> dict[str, Any]:
        knowledge_bases = config.setdefault("knowledge_bases", {})
        if kb_name not in knowledge_bases:
            knowledge_bases[kb_name] = {
                "path": kb_name,
                "description": f"Knowledge base: {kb_name}",
            }
        return knowledge_bases[kb_name]

    def get_kb_config(self, kb_name: str) -> dict[str, Any]:
        config = self._load_config()
        defaults = dict(config.get("defaults", {}))
        kb_config = dict(config.get("knowledge_bases", {}).get(kb_name, {}))
        merged = {
            "default_kb": defaults.get("default_kb"),
            "rag_provider": defaults.get("rag_provider", DEFAULT_PROVIDER),
            "search_mode": kb_config.get("search_mode") or defaults.get("search_mode", "hybrid"),
            "needs_reindex": bool(kb_config.get("needs_reindex", False)),
            **kb_config,
        }
        if is_connected_kb(kb_config):
            # Do not inject the default provider into an external record that
            # has no provider of its own. A linked record keeps its core
            # binding exactly as persisted; unknown types remain unavailable.
            if "rag_provider" in kb_config:
                merged["rag_provider"] = kb_config["rag_provider"]
            else:
                merged.pop("rag_provider", None)
        else:
            merged["rag_provider"] = normalize_provider_name(merged.get("rag_provider"))
        return merged

    @_config_write
    def set_kb_config(self, catalog: dict[str, Any], kb_name: str, config: dict[str, Any]) -> None:
        self._ensure_kb(catalog, kb_name).update(config)

    def set_rag_provider(self, kb_name: str, provider: str) -> None:
        self.set_kb_config(kb_name, {"rag_provider": normalize_provider_name(provider)})

    def get_provider_mode(self, provider: str) -> str:
        """Global default retrieval mode for an engine ("" when unset)."""
        modes = self._load_config().get("defaults", {}).get("provider_modes", {})
        return str(modes.get(provider, "")) if isinstance(modes, dict) else ""

    @_config_write
    def set_provider_mode(self, catalog: dict[str, Any], provider: str, mode: str) -> None:
        defaults = catalog.setdefault("defaults", _default_payload()["defaults"])
        modes = defaults.setdefault("provider_modes", {})
        modes[provider] = mode

    def get_all_configs(self) -> dict[str, Any]:
        return self._load_config()

    @_config_write
    def set_default_kb(self, catalog: dict[str, Any], kb_name: str | None) -> None:
        catalog.setdefault("defaults", _default_payload()["defaults"])["default_kb"] = kb_name

    def get_default_kb(self) -> str | None:
        return self._load_config().get("defaults", {}).get("default_kb")

    def sync_from_metadata(self, kb_name: str, kb_base_dir: Path) -> None:
        metadata_file = kb_base_dir / kb_name / "metadata.json"
        if not metadata_file.exists():
            return
        try:
            with open(metadata_file, "r", encoding="utf-8") as handle:
                metadata = json.load(handle)
        except Exception as exc:
            logger.warning(f"Failed to load KB metadata for {kb_name}: {exc}")
            return
        config: dict[str, Any] = {}
        if metadata.get("rag_provider"):
            raw_provider = metadata["rag_provider"]
            config["rag_provider"] = normalize_provider_name(raw_provider)
            if str(raw_provider).strip().lower() not in KNOWN_PROVIDERS:
                config["needs_reindex"] = True
        if metadata.get("search_mode"):
            config["search_mode"] = metadata["search_mode"]
        if config:
            self.set_kb_config(kb_name, config)

    def sync_all_from_metadata(self, kb_base_dir: Path) -> None:
        if not kb_base_dir.exists():
            return
        for kb_dir in kb_base_dir.iterdir():
            if kb_dir.is_dir() and not kb_dir.name.startswith("."):
                self.sync_from_metadata(kb_dir.name, kb_base_dir)


def get_kb_config_service() -> KnowledgeBaseConfigService:
    return KnowledgeBaseConfigService.get_instance(
        get_path_service().get_knowledge_bases_root() / "kb_config.json"
    )


__all__ = ["KnowledgeBaseConfigService", "get_kb_config_service"]
