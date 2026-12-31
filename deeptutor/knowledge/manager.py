#!/usr/bin/env python
# Modified by the Gradus project, 2026.
"""
Knowledge Base Manager

Manages multiple knowledge bases and provides utilities for accessing them.
"""

from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import stat
from threading import RLock
import time
from typing import Any

from deeptutor.knowledge.kb_types import (
    LINKED_KB_TYPE,
    external_root_of,
    is_connected_kb,
)
from deeptutor.knowledge.manifest import iter_kb_documents
from deeptutor.knowledge.metadata import MetadataReadError, read_library_metadata
from deeptutor.knowledge.naming import validate_knowledge_base_name
from deeptutor.services.file_io import atomic_write_json, shared_path_lock
from deeptutor.services.rag.factory import (
    KNOWN_PROVIDERS,
    LIBRARY_SEARCH_PROVIDER,
    normalize_provider_name,
)
from deeptutor.services.rag.library_search_readers import (
    has_library_identity,
    read_library_statuses,
    status_version_entry,
)
from deeptutor.services.rag.linked_kb import (
    STORED_PATH_DENIED,
    assert_raw_dir_allowed,
    assert_stored_path_allowed,
    raw_dir_allowed,
    stored_path_allowed,
)
from deeptutor.utils.file_types import FileTypeRouter

logger = logging.getLogger(__name__)


# How long an entry can be missing its KB directory before ``list_knowledge_bases``
# treats it as a stale orphan. The KB create flow writes the "initializing"
# config entry before the on-disk folder is created, so a too-short grace would
# let a list-call mid-creation racy-delete the entry. 60s is comfortably longer
# than the create handshake while still keeping multi-day zombies out.
_ORPHAN_PRUNE_GRACE_SECONDS = 60

# External/manual index changes are re-probed within this interval (#1711).
# Normal indexing writes kb_config.json, which invalidates the snapshot at once.
_CATALOG_CACHE_SECONDS = 2.0


def _entry_updated_after(kb_entry: dict | None, cutoff: datetime) -> bool:
    """Return True when the entry's ``updated_at`` is strictly after ``cutoff``.

    Entries without a parseable timestamp are treated as old (return False) —
    a long-stuck orphan that crashed before recording a timestamp should still
    get pruned.
    """
    if not isinstance(kb_entry, dict):
        return False
    raw = kb_entry.get("updated_at")
    if not isinstance(raw, str):
        return False
    try:
        return datetime.fromisoformat(raw) > cutoff
    except ValueError:
        return False


def _get_embedding_fingerprint() -> tuple[str, int] | None:
    """Return ``(model_name, dimension)`` of the active embedding config."""
    try:
        from deeptutor.services.embedding import get_embedding_config

        cfg = get_embedding_config()
        return (cfg.model, cfg.dim)
    except Exception:
        return None


def _reconcile_embedding_flags(knowledge_bases: dict, base_dir: Path | None = None) -> bool:
    """Reconcile provider bindings without probing library readiness.

    Returns ``True`` when any entry changed.
    """
    from deeptutor.services.rag.embedding_signature import signature_from_embedding_config

    fp = _get_embedding_fingerprint()
    signature = signature_from_embedding_config()
    changed = False
    if base_dir is not None:
        from deeptutor.services.rag.embedding_binding import reconcile_bindings

        changed = reconcile_bindings(knowledge_bases, base_dir)

    for kb_name, kb_entry in knowledge_bases.items():
        if not isinstance(kb_entry, dict):
            continue

        # Connected KBs (linked indexes) are pointers with no
        # embedding lifecycle we manage — compatibility is checked once at
        # connect time, never reconciled here.
        if is_connected_kb(kb_entry):
            continue

        if kb_entry.get("embedding_selection"):
            continue

        if signature is None and not fp:
            continue

    return changed


_MISSING = object()


def _merge_catalog(base: dict, ours: dict, current: dict) -> dict:
    """Three-way merge of this writer's catalog edits into the catalog on disk.

    *base* is what this writer last read, *ours* its edited copy and *current*
    a fresh read under the catalog lock. Keys this writer did not change keep
    the on-disk value, so another writer's change (for example a visibility
    toggle on a different library) is never reverted by a stale snapshot. When
    both writers changed the same non-dict value, this writer's value wins;
    two dicts are always merged key by key, never replaced wholesale.
    """
    merged: dict = {}
    for key in [*current, *(key for key in ours if key not in current)]:
        base_value = base.get(key, _MISSING)
        ours_value = ours.get(key, _MISSING)
        current_value = current.get(key, _MISSING)
        if ours_value == base_value:
            value = current_value
        elif current_value == base_value:
            value = ours_value
        elif isinstance(ours_value, dict) and isinstance(current_value, dict):
            # Merge field by field even when this writer's base lacked the
            # entry (both registered it concurrently): replacing the other
            # writer's entry would drop fields such as a completed hide.
            value = _merge_catalog(
                base_value if isinstance(base_value, dict) else {}, ours_value, current_value
            )
        else:
            value = ours_value
        if value is not _MISSING:
            merged[key] = deepcopy(value)
    return merged


class KnowledgeBaseManager:
    """Manager for knowledge bases"""

    @staticmethod
    def metadata_candidates(base_dir: str | Path) -> dict[str, dict]:
        """Read available metadata using listing rules, without repair or grants."""
        root = Path(base_dir)
        config_file = root / "kb_config.json"
        if not config_file.resolve().is_relative_to(root.resolve()):
            raise ValueError("Knowledge catalog escapes its store")
        with shared_path_lock(config_file):
            config = (
                json.loads(config_file.read_text(encoding="utf-8"))
                if config_file.exists()
                else {"knowledge_bases": {}}
            )
        if not isinstance(config, dict) or not isinstance(config.get("knowledge_bases"), dict):
            raise ValueError("Invalid knowledge catalog")
        result = {}
        grace_cutoff = datetime.now() - timedelta(seconds=_ORPHAN_PRUNE_GRACE_SECONDS)
        for name, entry in config["knowledge_bases"].items():
            validate_knowledge_base_name(name)
            if not isinstance(entry, dict):
                raise ValueError("Invalid knowledge entry")
            directory = root / entry.get("path", name)
            if not directory.resolve().is_relative_to(root.resolve()):
                raise ValueError("Knowledge directory escapes its store")
            if (
                is_connected_kb(entry)
                or not root.exists()
                or directory.exists()
                or _entry_updated_after(entry, grace_cutoff)
            ):
                result[name] = dict(entry)
        if root.exists():
            candidates = []
            for directory in root.iterdir():
                if not directory.is_dir() or directory.name.startswith(("__", ".")):
                    continue
                if not directory.resolve().is_relative_to(root.resolve()):
                    raise ValueError("Knowledge directory escapes its store")
                if directory.name in result:
                    continue
                if has_library_identity(directory):
                    candidates.append(directory)
            statuses = read_library_statuses(candidates)
            for directory in candidates:
                if statuses[directory]["usable"]:
                    validate_knowledge_base_name(directory.name)
                    result[directory.name] = {"path": directory.name}
        return result

    def __init__(self, base_dir="./data/knowledge_bases"):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

        # Config file to track knowledge bases
        self.config_file = self.base_dir / "kb_config.json"
        self._catalog_lock = RLock()
        self._config_cache = None
        self._info_cache: dict[tuple, tuple] = {}
        self._library_status_snapshot: dict[Path, dict[str, Any]] | None = None
        self._library_status_error: Exception | None = None
        self.config = self._load_config()

    @property
    def config(self) -> dict:
        return self._config_state

    @config.setter
    def config(self, value: dict) -> None:
        # Every (re)load also records the merge base for the next save.
        self._config_state = value
        self._config_base = deepcopy(value)

    def _catalog_revision(self) -> tuple:
        from deeptutor.access.account import get_current_user_or_none
        from deeptutor.services.rag.embedding_signature import signature_from_embedding_config
        from deeptutor.services.workspace.context import current_workspace_id

        try:
            stat_result = self.config_file.stat()
            revision = (stat_result.st_ino, stat_result.st_mtime_ns, stat_result.st_size)
        except FileNotFoundError:
            revision = None
        signature = signature_from_embedding_config()
        user = get_current_user_or_none()
        return (
            revision,
            signature.hash() if signature is not None else None,
            user.id if user is not None else None,
            current_workspace_id(),
        )

    def _load_config(self) -> dict:
        # The registry is atomic; one stat detects writes by other processes.
        # Single-flight the expensive reconciliation on slow volumes (#1711).
        with self._catalog_lock:
            revision = self._catalog_revision()
            cached = self._config_cache
            if cached and cached[0] == revision and time.monotonic() < cached[1]:
                return deepcopy(cached[2])
            config = self._read_and_reconcile_config()
            self._config_cache = (
                self._catalog_revision(),
                time.monotonic() + _CATALOG_CACHE_SECONDS,
                deepcopy(config),
            )
            return config

    def _read_and_reconcile_config(self, *, strict: bool = False, persist: bool = True) -> dict:
        """Load knowledge base configuration from the canonical kb_config.json file.

        The read, normalization and any normalization write happen under the
        shared catalog lock, so they never overwrite a concurrent writer's
        change. ``strict`` raises on an unreadable catalog instead of returning
        an empty one (a writer must not replace the catalog with nothing);
        ``persist=False`` leaves the normalization for the caller's own write.
        """
        with shared_path_lock(self.config_file):
            if not self.config_file.exists():
                return {"knowledge_bases": {}}
            try:
                content = self.config_file.read_text(encoding="utf-8")
                if not content.strip():
                    # Empty file, return default
                    return {"knowledge_bases": {}}
                config = json.loads(content)
                if not isinstance(config, dict):
                    raise ValueError("Invalid knowledge catalog")

                # Ensure knowledge_bases key exists
                if "knowledge_bases" not in config:
                    config["knowledge_bases"] = {}
                if not isinstance(config["knowledge_bases"], dict):
                    raise ValueError("Invalid knowledge catalog")

                # Migration: remove old "default" field if present; the next
                # save persists the removal.
                config.pop("default", None)
                config_changed = False

                # Migration: normalize unknown/removed providers to the default
                # and mark them for rebuild. Known non-default providers are
                # first-class engines and must be preserved.
                knowledge_bases = config.get("knowledge_bases", {})
                for kb_name, kb_entry in knowledge_bases.items():
                    if not isinstance(kb_entry, dict):
                        continue

                    # Connected KBs (linked indexes) are
                    # pointers with no index pipeline — none of the
                    # provider/embedding normalization below applies. Leave
                    # their type/external pointer untouched.
                    if is_connected_kb(kb_entry):
                        continue

                    raw_provider = kb_entry.get("rag_provider")
                    provider = normalize_provider_name(raw_provider)
                    if kb_entry.get("rag_provider") != provider:
                        kb_entry["rag_provider"] = provider
                        config_changed = True

                    raw_provider_text = str(raw_provider or "").strip().lower()
                    if raw_provider_text and raw_provider_text not in KNOWN_PROVIDERS:
                        if not kb_entry.get("needs_reindex", False):
                            kb_entry["needs_reindex"] = True
                            config_changed = True

                if _reconcile_embedding_flags(knowledge_bases, self.base_dir):
                    config_changed = True
            except Exception as e:
                if strict:
                    raise
                logger.warning(f"Error loading config: {e}")
                return {"knowledge_bases": {}}

            if config_changed and persist:
                # Opportunistic: the normalized copy is returned either way and
                # the next locked save persists it.
                try:
                    atomic_write_json(self.config_file, config, durable=True)
                except Exception as save_err:
                    logger.warning(f"Failed to persist normalized KB config: {save_err}")
            return config

    def _save_config(self):
        """Save knowledge base configuration.

        Written via temp-file + ``os.replace`` so concurrent readers only
        ever see the previous or the new file — ``open(..., "w")`` used to
        truncate the config before the lock was even acquired.

        Catalog writers share one thread/process lock. The catalog is reread
        under it and only this manager's own edits since its last read are
        merged in, so a concurrent visibility toggle or another library's
        progress update is never reverted by this manager's older snapshot.
        """
        with self._catalog_lock, shared_path_lock(self.config_file):
            current = self._read_and_reconcile_config(strict=True, persist=False)
            merged = _merge_catalog(self._config_base, self.config, current)
            atomic_write_json(self.config_file, merged, durable=True)
            self.config = merged
            self._config_cache = None
            self._info_cache.clear()

    def update_kb_status(
        self,
        name: str,
        status: str,
        progress: dict | None = None,
    ):
        """
        Update knowledge base status and progress in kb_config.json.

        Args:
            name: Knowledge base name
            status: Status string ("initializing", "processing", "ready", "error")
            progress: Optional progress dict with keys like:
                - stage: Current stage name
                - message: Human-readable message
                - percent: Progress percentage (0-100)
                - current: Current item number
                - total: Total items
                - file_name: Current file being processed
                - error: Error message (if status is "error")
        """
        # Reload config to get latest state
        self.config = self._load_config()

        if "knowledge_bases" not in self.config:
            self.config["knowledge_bases"] = {}

        if name not in self.config["knowledge_bases"]:
            # Auto-register if not exists
            self.config["knowledge_bases"][name] = {
                "path": name,
                "description": f"Knowledge base: {name}",
            }

        kb_config = self.config["knowledge_bases"][name]
        kb_config["status"] = status
        kb_config["updated_at"] = datetime.now().isoformat()
        index_changed = False
        indexed_count: int | None = None
        index_action: str | None = None
        if isinstance(progress, dict):
            raw_indexed_count = progress.get("indexed_count")
            if isinstance(raw_indexed_count, bool):
                indexed_count = int(raw_indexed_count)
            elif isinstance(raw_indexed_count, (int, float)):
                indexed_count = int(raw_indexed_count)
            elif isinstance(raw_indexed_count, str):
                try:
                    indexed_count = int(raw_indexed_count)
                except ValueError:
                    indexed_count = None

            index_changed = bool(progress.get("index_changed")) or (
                indexed_count is not None and indexed_count > 0
            )
            raw_index_action = progress.get("index_action")
            if isinstance(raw_index_action, str) and raw_index_action.strip():
                index_action = raw_index_action.strip()

        if status == "ready":
            # Ready KBs should look like stable resources in the UI instead of
            # permanently carrying a "completed" progress banner.
            kb_config.pop("progress", None)
            kb_config.pop("last_error", None)
            kb_config.pop("last_error_at", None)
            if progress is not None:
                kb_config["last_completed_at"] = (
                    progress.get("timestamp") or datetime.now().isoformat()
                )
                if index_changed:
                    kb_config["last_indexed_at"] = kb_config["last_completed_at"]
                    if indexed_count is not None:
                        kb_config["last_indexed_count"] = max(indexed_count, 0)
                    if index_action:
                        kb_config["last_indexed_action"] = index_action
        elif status == "error":
            if progress is not None:
                kb_config["progress"] = progress
                kb_config["last_error"] = progress.get("error") or progress.get("message")
                kb_config["last_error_at"] = progress.get("timestamp") or datetime.now().isoformat()
        elif progress is not None:
            kb_config["progress"] = progress

        if status == "ready":
            if not kb_config.get("embedding_selection"):
                fp = _get_embedding_fingerprint()
                if fp:
                    kb_config["embedding_model"], kb_config["embedding_dim"] = fp
            # Record the active signature + the on-disk version registry so
            # the UI can render version chips without recomputing.
            from deeptutor.services.rag.embedding_binding import entry_signature

            sig = entry_signature(kb_config)
            if sig is not None and not kb_config.get("embedding_selection"):
                kb_config["embedding_signature"] = sig.hash()

        try:
            self._save_config()
        except Exception as exc:
            logger.log(
                logging.WARNING if status == "ready" else logging.ERROR,
                f"Failed to persist KB status update for '{name}' (status='{status}'): {exc}",
            )
            raise

    def get_kb_entry(self, name: str) -> dict | None:
        """The KB's raw ``kb_config.json`` record, or ``None`` if unregistered.

        A cheap read for callers that need the registered facts (provider,
        status, connected-KB pointers) without paying for :meth:`get_info`,
        which additionally probes every index version on disk — and parses a
        provider's docstore to do it.
        """
        self.config = self._load_config()
        entry = self.config.get("knowledge_bases", {}).get(name)
        return dict(entry) if isinstance(entry, dict) else None

    def get_kb_status(self, name: str) -> dict | None:
        """Get status and progress for a knowledge base."""
        self.config = self._load_config()
        kb_config = self.config.get("knowledge_bases", {}).get(name)
        if not kb_config:
            return None
        return {
            "status": kb_config.get("status", "unknown"),
            "progress": kb_config.get("progress"),
            "updated_at": kb_config.get("updated_at"),
        }

    def list_knowledge_bases(self) -> list[str]:
        with self._catalog_lock:
            return self._list_knowledge_bases()

    def _list_knowledge_bases(self) -> list[str]:
        """List all available knowledge bases.

        This method:
        1. Loads registered KBs from kb_config.json
        2. Drops registered entries whose on-disk directory no longer exists
           (orphans from failed inits or manual ``rm -rf`` of a KB folder).
        3. Scans the directory for existing KBs not yet registered
        4. Auto-registers discovered KBs with valid raw/index structure
        """
        # Always reload config from file to ensure we have the latest data
        self.config = self._load_config()

        config_kbs = self.config.get("knowledge_bases", {})
        kb_list: set[str] = set()
        config_changed = False

        # Filter out orphan entries whose KB directory is gone. The on-disk
        # folder is the source of truth for existence — without it the KB
        # has no documents, no index, and surfacing it in the UI just shows
        # zombies that the user can't act on.
        #
        # Grace period: a freshly-created KB writes its config entry before
        # ``create_directory_structure`` mkdir-s the folder (so the UI can
        # render the "initializing" row immediately). If ``list`` races into
        # that window we'd prune a perfectly healthy in-flight KB. Skip the
        # prune when ``updated_at`` is recent enough that an init could still
        # be wiring things up.
        base_exists = self.base_dir.exists()
        grace_cutoff = datetime.now() - timedelta(seconds=_ORPHAN_PRUNE_GRACE_SECONDS)
        for kb_name, kb_entry in list(config_kbs.items()):
            # Connected KBs (linked indexes) live outside
            # ``base_dir`` — they have no on-disk KB folder by design, so the
            # orphan prune below would wrongly delete them. Keep them
            # unconditionally.
            if is_connected_kb(kb_entry):
                kb_list.add(kb_name)
                continue
            rel_path = (kb_entry or {}).get("path", kb_name)
            kb_dir = self.base_dir / rel_path
            if base_exists and not kb_dir.exists():
                if _entry_updated_after(kb_entry, grace_cutoff):
                    kb_list.add(kb_name)
                    continue
                logger.warning(
                    "Pruning orphaned KB entry '%s': directory %s no longer exists.",
                    kb_name,
                    kb_dir,
                )
                del config_kbs[kb_name]
                config_changed = True
                continue
            kb_list.add(kb_name)

        discovered = []
        if base_exists:
            for item in self.base_dir.iterdir():
                if not item.is_dir() or item.name.startswith(("__", ".")):
                    continue

                # Skip if already in config
                if item.name in kb_list:
                    continue

                if has_library_identity(item):
                    discovered.append(item)

        status_directories = [
            self.base_dir / (entry or {}).get("path", name)
            for name, entry in config_kbs.items()
            if not is_connected_kb(entry)
            and (self.base_dir / (entry or {}).get("path", name)).is_dir()
            and has_library_identity(self.base_dir / (entry or {}).get("path", name))
        ]
        status_directories.extend(discovered)
        self._library_status_error = None
        try:
            self._library_status_snapshot = read_library_statuses(status_directories)
        except Exception as exc:
            self._library_status_snapshot = {}
            self._library_status_error = exc
            logger.warning("Library status unavailable while listing knowledge bases: %s", exc)

        for name, entry in config_kbs.items():
            if not isinstance(entry, dict) or entry.get("embedding_selection"):
                continue
            status = (self._library_status_snapshot or {}).get(
                self.base_dir / entry.get("path", name)
            )
            if status is not None and status["usable"] and entry.get("embedding_mismatch"):
                entry.pop("embedding_mismatch", None)
                if entry.get("needs_reindex"):
                    entry["needs_reindex"] = False
                config_changed = True

        for item in discovered:
            status = (self._library_status_snapshot or {}).get(item)
            if status is not None and status["usable"]:
                # Auto-register this KB to kb_config.json
                kb_list.add(item.name)
                self._auto_register_kb(item.name, status=status)
                config_changed = True

        # Save config if we pruned orphans or registered new KBs
        if config_changed:
            self._save_config()

        return sorted(kb_list)

    def _auto_register_kb(self, name: str, *, status: dict[str, Any] | None = None):
        """Auto-register an existing KB to kb_config.json.

        Reads info from metadata.json (if exists) for backward compatibility.
        """
        kb_dir = self.base_dir / name
        # Default values
        kb_entry: dict[str, Any] = {
            "path": name,
            "description": f"Knowledge base: {name}",
            "updated_at": datetime.now().isoformat(),
        }

        # Try to read metadata.json for existing info (backward compatibility)
        metadata_file = kb_dir / "metadata.json"
        if metadata_file.exists():
            try:
                with open(metadata_file, encoding="utf-8") as f:
                    metadata = json.load(f)
                # Migrate relevant fields
                if metadata.get("description"):
                    kb_entry["description"] = metadata["description"]
                if metadata.get("rag_provider"):
                    raw_provider = str(metadata["rag_provider"]).strip().lower()
                    kb_entry["rag_provider"] = normalize_provider_name(raw_provider)
                    if raw_provider and raw_provider not in KNOWN_PROVIDERS:
                        kb_entry["needs_reindex"] = True
                if metadata.get("created_at"):
                    kb_entry["created_at"] = metadata["created_at"]
                if metadata.get("last_updated"):
                    kb_entry["updated_at"] = metadata["last_updated"]
                if metadata.get("last_indexed_at"):
                    kb_entry["last_indexed_at"] = metadata["last_indexed_at"]
                elif metadata.get("last_updated"):
                    kb_entry["last_indexed_at"] = metadata["last_updated"]
                if metadata.get("last_indexed_count") is not None:
                    kb_entry["last_indexed_count"] = metadata["last_indexed_count"]
                if metadata.get("last_indexed_action"):
                    kb_entry["last_indexed_action"] = metadata["last_indexed_action"]
            except Exception as e:
                logger.warning(f"Failed to read metadata.json for '{name}': {e}")

        # Detect rag_provider from storage type if not set
        if has_library_identity(kb_dir):
            kb_entry["rag_provider"] = LIBRARY_SEARCH_PROVIDER
        provider = normalize_provider_name(kb_entry.get("rag_provider"))
        if status is None and provider == LIBRARY_SEARCH_PROVIDER and has_library_identity(kb_dir):
            status = read_library_statuses([kb_dir])[kb_dir]
        if status is not None and status["usable"]:
            kb_entry["status"] = "ready"
        else:
            kb_entry["status"] = "unknown"

        # Add to config
        if "knowledge_bases" not in self.config:
            self.config["knowledge_bases"] = {}
        # Preserve an admin-set student visibility flag across the wholesale
        # rebuild so re-discovering a library does not re-share a hidden one.
        previous = self.config["knowledge_bases"].get(name) or {}
        if "visible_to_students" in previous:
            kb_entry["visible_to_students"] = previous["visible_to_students"]
        self.config["knowledge_bases"][name] = kb_entry

        logger.info(f"Auto-registered KB '{name}' to kb_config.json")

    def register_linked_kb(
        self,
        name: str,
        external_path: str,
        provider: str,
        *,
        description: str = "",
        stats: dict | None = None,
    ) -> dict:
        """Register a pointer to a pre-built engine index as a ``linked`` KB.

        This creates no folder under
        ``base_dir`` and runs no index pipeline: it records an
        ``external_path`` the bound ``provider`` reads in place, so retrieval
        skips indexing entirely. ``stats`` (embedding model/dim/signature, doc
        count) is surfaced read-only in the UI. Callers should validate the
        folder with the probe helper first; this only guards basic invariants.
        Raises ``ValueError`` on a missing/invalid path or a name clash.
        """
        name = validate_knowledge_base_name(name)
        provider = normalize_provider_name(provider)
        folder = Path(external_path).expanduser()
        if not folder.is_dir():
            raise ValueError(f"Folder path is not a directory: {external_path}")

        self.config = self._load_config()
        knowledge_bases = self.config.setdefault("knowledge_bases", {})
        if name in knowledge_bases:
            raise ValueError(f"A knowledge base named '{name}' already exists.")

        now = datetime.now().isoformat()
        entry: dict[str, Any] = {
            "path": name,
            "type": LINKED_KB_TYPE,
            "external_path": str(folder.resolve()),
            "rag_provider": provider,
            "description": description or f"Linked {provider} index: {name}",
            "status": "ready",
            "needs_reindex": False,
            "created_at": now,
            "updated_at": now,
        }
        for key in ("embedding_model", "embedding_dim", "embedding_signature"):
            if stats and stats.get(key) is not None:
                entry[key] = stats[key]
        if stats and stats.get("doc_count") is not None:
            entry["last_indexed_count"] = stats["doc_count"]
            entry["last_indexed_action"] = "link"
        knowledge_bases[name] = entry
        self._save_config()
        return entry

    def get_knowledge_base_path(self, name: str | None = None) -> Path:
        """Get path to a knowledge base.

        Connected KBs (linked indexes) live outside
        ``base_dir`` — resolve them to their external pointer so callers that
        ask for "where is this KB's data" reach the right place.
        """
        self.config = self._load_config()
        if name is None:
            name = self.config.get("default")
            if name is None:
                raise ValueError("No default knowledge base set")

        entry = self.config.get("knowledge_bases", {}).get(name, {})
        if is_connected_kb(entry) and entry.get("type") != LINKED_KB_TYPE:
            raise ValueError(f"Unsupported knowledge base type: {entry.get('type')}")
        external = external_root_of(entry)
        if external:
            assert_stored_path_allowed(self.base_dir, external)
            folder = Path(external).expanduser()
            if not folder.is_dir():
                raise ValueError(f"Linked folder is no longer available: {external}")
            assert_raw_dir_allowed(self.base_dir, folder)
            return folder

        kb_dir = self.base_dir / name
        if not kb_dir.exists():
            raise ValueError(f"Knowledge base not found: {name}")

        assert_raw_dir_allowed(self.base_dir, kb_dir)
        return kb_dir

    def set_default(self, name: str):
        """Set default knowledge base using centralized config service."""
        if name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {name}")

        # Persist default KB selection via the canonical KB config service.
        try:
            from deeptutor.services.config import get_kb_config_service

            kb_config_service = get_kb_config_service()
            kb_config_service.set_default_kb(name)
        except Exception as e:
            logger.warning(f"Failed to save default to centralized config: {e}")

    def get_default(self, *, available_names: list[str] | None = None) -> str | None:
        """
        Get default knowledge base name.

        Priority:
        1. Canonical KB config service (`data/knowledge_bases/kb_config.json`)
        2. First knowledge base in the list (auto-fallback)

        Args:
            available_names: An already-reconciled knowledge-base list. Passing
                this avoids rescanning every index when the caller just listed
                the available knowledge bases.
        """
        kb_list = available_names if available_names is not None else self.list_knowledge_bases()

        # Try centralized config first
        try:
            from deeptutor.services.config import get_kb_config_service

            kb_config_service = get_kb_config_service()
            default_kb = kb_config_service.get_default_kb()
            if default_kb and default_kb in kb_list:
                return default_kb
        except Exception:
            pass

        # Fallback to first knowledge base in sorted list
        if kb_list:
            return kb_list[0]

        return None

    @staticmethod
    def _embedding_fields(kb_config: dict) -> dict:
        """Extract embedding fingerprint fields from a KB config entry."""
        fields = {}
        for key in ("embedding_model", "embedding_dim", "embedding_selection", "embedding_status"):
            val = kb_config.get(key)
            if val is not None:
                fields[key] = val
        if kb_config.get("embedding_mismatch"):
            fields["embedding_mismatch"] = True
        return fields

    def get_metadata(self, name: str | None = None) -> dict:
        """Get knowledge base metadata.

        Source:
        1. kb_config.json (authoritative source)
        """
        kb_name = name
        if kb_name is None:
            kb_name = self.get_default()
            if kb_name is None:
                return {}

        # First, try kb_config.json (authoritative source)
        self.config = self._load_config()
        kb_config = self.config.get("knowledge_bases", {}).get(kb_name, {})

        if kb_config:
            # Build metadata from config
            metadata = {
                "name": kb_name,
                "description": kb_config.get("description", f"Knowledge base: {kb_name}"),
                "rag_provider": normalize_provider_name(kb_config.get("rag_provider")),
                "needs_reindex": bool(kb_config.get("needs_reindex", False)),
                "created_at": kb_config.get("created_at"),
                "last_updated": kb_config.get("updated_at"),
                "last_indexed_at": kb_config.get("last_indexed_at"),
                "last_indexed_count": kb_config.get("last_indexed_count"),
                "last_indexed_action": kb_config.get("last_indexed_action"),
                # Connected-KB fields (None for ordinary indexed KBs, dropped below).
                "type": kb_config.get("type"),
                "external_path": kb_config.get("external_path"),
            }
            metadata.update(self._embedding_fields(kb_config))
            # Remove None values
            metadata = {k: v for k, v in metadata.items() if v is not None}
            return metadata

        return {}

    def get_info(
        self,
        name: str | None = None,
        *,
        refresh_config: bool = True,
        default_name: str | None = None,
    ) -> dict:
        if refresh_config:
            return self._get_info(name, default_name=default_name)
        with self._catalog_lock:
            key = (name, default_name)
            revision = (
                self._catalog_revision(),
                json.dumps(
                    self.config.get("knowledge_bases", {}).get(name or default_name, {}),
                    sort_keys=True,
                    default=str,
                ),
            )
            cached = self._info_cache.get(key)
            if cached and cached[0] == revision and time.monotonic() < cached[1]:
                return deepcopy(cached[2])
            info = self._get_info(name, refresh_config=False, default_name=default_name)
            # Keep only the current catalog's entries, including connected KBs.
            if len(self._info_cache) >= max(1, len(self.config.get("knowledge_bases", {})) * 2):
                self._info_cache.clear()
            self._info_cache[key] = (
                revision,
                time.monotonic() + _CATALOG_CACHE_SECONDS,
                deepcopy(info),
            )
            return info

    def _get_info(
        self,
        name: str | None = None,
        *,
        refresh_config: bool = True,
        default_name: str | None = None,
    ) -> dict:
        """Get detailed information about a knowledge base.

        This method:
        1. Gets the KB name (from parameter or default)
        2. Reads all config from kb_config.json (authoritative source)
        3. Falls back to metadata.json for legacy KBs
        4. Collects statistics about files and RAG status

        Args:
            name: Knowledge-base name, or the configured default when omitted.
            refresh_config: Reload and reconcile the complete configuration.
                Bulk callers that just invoked :meth:`list_knowledge_bases`
                can reuse that snapshot by passing ``False``.
            default_name: A pre-resolved default name for bulk callers. This
                avoids rescanning the knowledge-base list for every item.
        """
        # Reload config to get latest status
        if refresh_config:
            self.config = self._load_config()

        resolved_default = default_name
        if resolved_default is None:
            resolved_default = self.get_default()

        kb_name = name or resolved_default
        if kb_name is None:
            raise ValueError("No knowledge base name provided and no default set")

        # Get config from kb_config.json (authoritative source)
        kb_config = self.config.get("knowledge_bases", {}).get(kb_name, {})

        # Connected KBs live outside ``base_dir``; resolve to their external
        # pointer so the on-disk stats/index-version scan below reflect reality.
        external = external_root_of(kb_config)
        # A refused pointer is never opened; the entry stays listed so its owner
        # can delete it.
        refused = bool(external) and not stored_path_allowed(self.base_dir, external)
        unsupported = is_connected_kb(kb_config) and kb_config.get("type") != LINKED_KB_TYPE
        readable = not refused and not unsupported
        kb_dir = (
            Path(external).expanduser() if external and not refused else self.base_dir / kb_name
        )
        status = kb_config.get("status")
        progress = kb_config.get("progress")
        description = kb_config.get("description", f"Knowledge base: {kb_name}")
        rag_provider = normalize_provider_name(kb_config.get("rag_provider"))
        if readable and kb_dir.is_dir() and has_library_identity(kb_dir):
            rag_provider = LIBRARY_SEARCH_PROVIDER
        needs_reindex = bool(kb_config.get("needs_reindex", False))
        created_at = kb_config.get("created_at")
        updated_at = kb_config.get("updated_at")

        live_status = status in {"initializing", "processing"}
        if live_status and isinstance(progress, dict):
            live_status = progress.get("stage") not in {"completed", "error"}
        effective_needs_reindex = needs_reindex and not live_status

        # KB might not have a directory yet if still initializing
        dir_exists = readable and kb_dir.exists()
        index_versions: list[dict[str, Any]] = []
        has_ready_provider = False
        provider_error_summary = ""
        status_error: Exception | None = None
        service_managed = readable and (
            kb_config.get("type") == LINKED_KB_TYPE or has_library_identity(kb_dir)
        )
        if (
            dir_exists
            and rag_provider == LIBRARY_SEARCH_PROVIDER
            and service_managed
            and has_library_identity(kb_dir)
        ):
            try:
                service_status = (
                    self._library_status_snapshot.get(kb_dir)
                    if self._library_status_snapshot is not None
                    else None
                )
                if service_status is None:
                    if self._library_status_error is not None:
                        raise self._library_status_error
                    service_status = read_library_statuses([kb_dir])[kb_dir]
                if not (
                    service_status["fulltext_schema_version"] is None
                    and service_status["reason_code"] == "vector_index_missing"
                ):
                    index_versions = [status_version_entry(kb_dir, service_status, rag_provider)]
                has_ready_provider = bool(service_status["usable"])
                if not has_ready_provider and index_versions:
                    provider_error_summary = index_versions[0]["failure_summary"]
            except Exception as exc:
                status_error = exc
                provider_error_summary = f"Library search status unavailable: {exc}"
        if (
            status_error is None
            and dir_exists
            and rag_provider == LIBRARY_SEARCH_PROVIDER
            and (service_managed or (not external and (kb_dir / "metadata.json").is_file()))
            and not has_ready_provider
            and not index_versions
            and status in {None, "ready"}
        ):
            status = "unknown"

        if status_error is not None:
            status = "error"
            progress = {
                "stage": "error",
                "message": "Library search status is unavailable.",
                "error": provider_error_summary,
            }

        # For KBs without status field, determine status from the provider index.
        if effective_needs_reindex:
            status = "needs_reindex"
        elif status == "ready" and not has_ready_provider and provider_error_summary:
            status = "error"
            progress = {
                "stage": "error",
                "message": "Previous indexing failed.",
                "error": provider_error_summary,
            }
        elif (
            status in {"processing", "initializing"}
            and has_ready_provider
            and not (isinstance(progress, dict) and progress.get("stage") == "error")
        ):
            # A ready index version exists on disk but the persisted status is
            # still a "live" sentinel — typically because the progress writer
            # crashed (or the process was killed) after the index was finalised
            # but before status was promoted to "ready". Recover the actual
            # state on read so the UI does not show a perpetual processing
            # banner. The persistent kb_config.json is left untouched; the
            # next legitimate update_kb_status() call will clean it up.
            # See issue #418.
            status = "ready"
            progress = None
        elif not status and dir_exists:
            if has_ready_provider:
                status = "ready"
            else:
                status = "unknown"
        elif not status:
            status = "unknown"

        if refused:
            status = "error"
            progress = {
                "stage": "error",
                "message": STORED_PATH_DENIED,
                "error": STORED_PATH_DENIED,
            }
        elif unsupported:
            status = "error"
            message = f"Unsupported knowledge base type: {kb_config.get('type')}"
            progress = {"stage": "error", "message": message, "error": message}

        # Build metadata from kb_config.json (authoritative source)
        metadata = {
            "name": kb_name,
            "description": description,
            "rag_provider": rag_provider,
            "needs_reindex": effective_needs_reindex,
        }
        if created_at:
            metadata["created_at"] = created_at
        if updated_at:
            metadata["last_updated"] = updated_at
        if kb_config.get("last_indexed_at"):
            metadata["last_indexed_at"] = kb_config.get("last_indexed_at")
        if kb_config.get("last_indexed_count") is not None:
            metadata["last_indexed_count"] = kb_config.get("last_indexed_count")
        if kb_config.get("last_indexed_action"):
            metadata["last_indexed_action"] = kb_config.get("last_indexed_action")
        if kb_config.get("last_error"):
            metadata["last_error"] = kb_config.get("last_error")
        if kb_config.get("last_error_at"):
            metadata["last_error_at"] = kb_config.get("last_error_at")
        # Connected-KB fields, so the UI can badge it and show the path.
        if kb_config.get("type"):
            metadata["type"] = kb_config.get("type")
        if kb_config.get("external_path"):
            metadata["external_path"] = kb_config.get("external_path")
        metadata.update(self._embedding_fields(kb_config))

        # Remove None values
        metadata = {k: v for k, v in metadata.items() if v is not None}

        info = {
            "name": kb_name,
            "path": str(kb_dir),
            "is_default": kb_name == resolved_default,
            "metadata": metadata,
            "status": status,
            "progress": progress,
        }

        # Count files - handle errors gracefully
        raw_dir = kb_dir / "raw" if dir_exists and raw_dir_allowed(self.base_dir, kb_dir) else None
        images_dir = kb_dir / "images" if dir_exists else None
        content_list_dir = kb_dir / "content_list" if dir_exists else None

        raw_count = 0
        images_count = 0
        content_lists_count = 0

        if dir_exists:
            try:
                # One definition of "a document in a KB", shared with the chat
                # manifest / ``kb_files`` so a user is never told two different
                # counts for the same KB (see :mod:`deeptutor.knowledge.manifest`).
                raw_count = sum(1 for _ in iter_kb_documents(raw_dir)) if raw_dir else 0
            except Exception:
                pass

            try:
                images_count = (
                    len([f for f in images_dir.iterdir() if f.is_file()]) if images_dir else 0
                )
            except Exception:
                pass

            try:
                content_lists_count = (
                    len(list(content_list_dir.glob("*.json"))) if content_list_dir else 0
                )
            except Exception:
                pass

        # Check rag_initialized from provider-owned real output, not metadata alone.
        rag_initialized = has_ready_provider

        from deeptutor.services.rag.embedding_binding import entry_signature

        active_signature = entry_signature(kb_config)
        active_match = rag_initialized

        if kb_config.get("embedding_status") in {"missing", "changed", "unconfigured"}:
            active_match = False

        info["statistics"] = {
            "raw_documents": raw_count,
            "images": images_count,
            "content_lists": content_lists_count,
            "rag_initialized": rag_initialized,
            "rag_provider": rag_provider,
            "needs_reindex": effective_needs_reindex,
            "index_versions": index_versions,
            "active_signature": active_signature.hash() if active_signature else None,
            "active_match": active_match,
            # Include status and progress in statistics for backward compatibility
            "status": status,
            "progress": progress,
        }

        return info

    def delete_knowledge_base(self, name: str, confirm: bool = False) -> bool:
        """
        Delete a knowledge base

        Args:
            name: Knowledge base name
            confirm: If True, skip confirmation (use with caution!)

        Returns:
            True if deleted successfully
        """
        # Look up against the raw config rather than ``list_knowledge_bases``:
        # the latter prunes orphan entries (dir missing) as a side effect, so
        # calling it here would race-delete the entry we are about to clean up
        # and then raise "not found" on the now-empty config.
        self.config = self._load_config()
        config_kbs = self.config.get("knowledge_bases", {})
        if name not in config_kbs and not (self.base_dir / name).exists():
            raise ValueError(f"Knowledge base not found: {name}")

        # Resolve the directory directly to stay idempotent: if the on-disk
        # folder was already removed (e.g. manually rm-rf'd) we still want to
        # purge the orphaned entry from kb_config.json instead of failing.
        kb_dir = self.base_dir / name
        dir_exists = kb_dir.exists()

        # External records, including unknown kinds, own no managed directory.
        # Delete only the pointer, never external files or a same-named local folder.
        entry = config_kbs.get(name, {})
        connected = is_connected_kb(entry)
        if connected:
            dir_exists = False
        if not confirm:
            # Ask for confirmation in CLI
            print(f"⚠️  Warning: This will permanently delete the knowledge base '{name}'")
            print(f"   Path: {kb_dir}")
            response = input("Are you sure? Type 'yes' to confirm: ")
            if response.lower() != "yes":
                print("Deletion cancelled.")
                return False

        if dir_exists:

            def _on_rmtree_error(func, path, exc_info):
                exc = exc_info[1]
                if isinstance(exc, FileNotFoundError):
                    # Race: something else removed the entry between walk and unlink.
                    return
                # On Windows (and some bind-mounted filesystems) a read-only bit
                # or a stale handle from a failed RAG init can block removal.
                # Clear the read-only bit and retry once; if it still fails, log
                # and continue so the config entry gets cleaned up regardless —
                # leaving the KB stuck in the list is worse than orphan files on
                # disk (issue #370).
                try:
                    current_mode = os.stat(path).st_mode
                    writable_mode = current_mode | stat.S_IWRITE
                    if stat.S_ISDIR(current_mode):
                        # POSIX directories need execute permission to remain
                        # traversable. Replacing the whole mode with S_IWRITE
                        # leaves an orphan that even later cleanup cannot enter.
                        writable_mode |= stat.S_IXUSR
                    os.chmod(path, writable_mode)
                    func(path)
                except Exception as retry_exc:
                    logger.warning(
                        f"Could not remove '{path}' while deleting KB '{name}': "
                        f"{retry_exc}. Continuing; orphan files may remain on disk."
                    )

            shutil.rmtree(kb_dir, onerror=_on_rmtree_error)
        elif not connected:
            logger.warning(
                f"KB directory '{kb_dir}' missing on disk; cleaning up orphaned config entry."
            )

        # Remove from config
        if name in self.config.get("knowledge_bases", {}):
            del self.config["knowledge_bases"][name]

        # Update default if this was the default
        if self.config.get("default") == name:
            remaining = [n for n in self.config.get("knowledge_bases", {}).keys() if n != name]
            self.config["default"] = sorted(remaining)[0] if remaining else None

        self._save_config()
        return True

    def link_folder(self, kb_name: str, folder_path: str) -> dict:
        """
        Link a local folder to a knowledge base.

        Args:
            kb_name: Knowledge base name
            folder_path: Path to local folder (supports ~, relative paths)

        Returns:
            Dict with folder info including id, path, and file count

        Raises:
            ValueError: If KB not found or folder doesn't exist
        """
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")

        # Normalize path (cross-platform: handles ~, relative paths, etc.)
        folder = Path(folder_path).expanduser().resolve()

        if not folder.exists():
            raise ValueError(f"Folder does not exist: {folder}")
        if not folder.is_dir():
            raise ValueError(f"Path is not a directory: {folder}")

        files = FileTypeRouter.collect_supported_files(folder, recursive=True)

        # Generate folder ID

        folder_id = hashlib.md5(  # noqa: S324
            str(folder).encode(), usedforsecurity=False
        ).hexdigest()[:8]

        # Load existing linked folders from metadata
        kb_dir = self.base_dir / kb_name
        metadata_file = kb_dir / "metadata.json"
        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            linked = metadata.setdefault("linked_folders", [])
            for item in linked:
                if item["id"] == folder_id:
                    return item

            folder_info = {
                "id": folder_id,
                "path": str(folder),
                "added_at": datetime.now().isoformat(),
                "file_count": len(files),
                "last_sync": None,
            }
            linked.append(folder_info)
            atomic_write_json(metadata_file, metadata)

        return folder_info

    def get_linked_folders(self, kb_name: str) -> list[dict]:
        """
        Get list of linked folders for a knowledge base.

        Args:
            kb_name: Knowledge base name

        Returns:
            List of linked folder info dicts
        """
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")

        kb_dir = self.base_dir / kb_name
        metadata_file = kb_dir / "metadata.json"

        metadata = read_library_metadata(metadata_file)
        return metadata.get("linked_folders", [])

    def unlink_folder(self, kb_name: str, folder_id: str) -> bool:
        """
        Unlink a folder from a knowledge base.

        Args:
            kb_name: Knowledge base name
            folder_id: Folder ID to unlink

        Returns:
            True if unlinked successfully, False if not found
        """
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")

        kb_dir = self.base_dir / kb_name
        metadata_file = kb_dir / "metadata.json"

        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            linked = metadata.get("linked_folders", [])
            new_linked = [f for f in linked if f["id"] != folder_id]
            if len(new_linked) == len(linked):
                return False
            metadata["linked_folders"] = new_linked
            atomic_write_json(metadata_file, metadata)

        return True

    def detect_folder_changes(self, kb_name: str, folder_id: str) -> dict:
        """
        Detect new and modified files in a linked folder since last sync.

        This enables automatic sync of changes from local folders that may
        be synced with cloud services like SharePoint, Google Drive, etc.

        Args:
            kb_name: Knowledge base name
            folder_id: Folder ID to check for changes

        Returns:
            Dict with 'new_files', 'modified_files', and 'has_changes' keys
        """
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")

        # Get folder info
        folders = self.get_linked_folders(kb_name)
        folder_info = next((f for f in folders if f["id"] == folder_id), None)

        if not folder_info:
            raise ValueError(f"Linked folder not found: {folder_id}")

        folder_path = Path(folder_info["path"]).expanduser().resolve()
        synced_files = folder_info.get("synced_files", {})

        new_files = []
        modified_files = []

        for file_path in FileTypeRouter.collect_supported_files(folder_path, recursive=True):
            file_str = str(file_path)
            file_mtime = datetime.fromtimestamp(file_path.stat().st_mtime)

            if file_str in synced_files:
                # Check if modified since last sync
                prev_mtime_str = synced_files[file_str]
                try:
                    prev_mtime = datetime.fromisoformat(prev_mtime_str)
                    if file_mtime > prev_mtime:
                        modified_files.append(file_str)
                except Exception:
                    modified_files.append(file_str)
            else:
                # New file (not in synced files)
                new_files.append(file_str)

        return {
            "new_files": sorted(new_files),
            "modified_files": sorted(modified_files),
            "has_changes": len(new_files) > 0 or len(modified_files) > 0,
            "new_count": len(new_files),
            "modified_count": len(modified_files),
        }

    def update_folder_sync_state(
        self,
        kb_name: str,
        folder_id: str,
        synced_files: list[str],
        source_mtimes: dict[str, str] | None = None,
    ):
        """
        Update the sync state for a linked folder after successful sync.

        Records which files were synced and their modification times,
        enabling future change detection.

        Args:
            kb_name: Knowledge base name
            folder_id: Folder ID
            synced_files: List of file paths that were successfully synced
            source_mtimes: Modification times captured before source staging.
        """
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")

        kb_dir = self.base_dir / kb_name
        metadata_file = kb_dir / "metadata.json"

        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            linked = metadata.get("linked_folders", [])
            for folder in linked:
                if folder["id"] == folder_id:
                    folder["last_sync"] = datetime.now().isoformat()
                    file_states = folder.get("synced_files", {})
                    for file_path in synced_files:
                        try:
                            if source_mtimes is not None:
                                if file_path in source_mtimes:
                                    file_states[file_path] = source_mtimes[file_path]
                            else:
                                p = Path(file_path)
                                if p.exists():
                                    mtime = datetime.fromtimestamp(p.stat().st_mtime)
                                    file_states[file_path] = mtime.isoformat()
                        except Exception as exc:
                            # Missing mtimes must be retried on the next sync.
                            logger.warning(
                                f"Failed to record sync state for '{file_path}' in folder "
                                f"'{folder_id}' of KB '{kb_name}': {exc}"
                            )
                    folder["synced_files"] = file_states
                    folder["file_count"] = len(file_states)
                    atomic_write_json(metadata_file, metadata)
                    break

    # ------------------------------------------------------------------
    # GitHub source management
    # ------------------------------------------------------------------

    def add_github_source(
        self, kb_name, repo, branch="main", path="", glob="*.md", *, added_by=None
    ):
        """Register a GitHub repo as a document source for a KB.

        ``added_by`` is the account whose materials the synced files become.
        """
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")
        repo_clean = repo.strip().rstrip("/")
        if repo_clean.endswith(".git"):
            repo_clean = repo_clean[:-4]
        if "github.com/" in repo_clean:
            repo_clean = repo_clean.split("github.com/", 1)[-1]
        repo_clean = repo_clean.strip("/")
        source_id = hashlib.md5(  # noqa: S324
            f"{repo_clean}:{branch}:{path}".encode(), usedforsecurity=False
        ).hexdigest()[:8]
        kb_dir = self.base_dir / kb_name
        metadata_file = kb_dir / "metadata.json"
        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            sources = metadata.get("github_sources", [])
            for existing in sources:
                if existing.get("id") == source_id:
                    return existing
            source_info = {
                "id": source_id,
                "repo": repo_clean,
                "branch": branch,
                "path": path,
                "glob": glob,
                "enabled": True,
                "last_synced_sha": "",
                "last_synced_at": "",
                "last_sync_status": "pending",
                "last_sync_error": None,
                "files_synced": 0,
                "added_at": datetime.now().isoformat(),
            }
            if added_by:
                source_info["added_by"] = added_by
            sources.append(source_info)
            metadata["github_sources"] = sources
            atomic_write_json(metadata_file, metadata)
        return source_info

    def remove_github_source(self, kb_name, source_id):
        """Remove a GitHub source from a KB."""
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")
        metadata_file = self.base_dir / kb_name / "metadata.json"
        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            sources = metadata.get("github_sources", [])
            new_sources = [s for s in sources if s.get("id") != source_id]
            if len(new_sources) == len(sources):
                return False
            metadata["github_sources"] = new_sources
            atomic_write_json(metadata_file, metadata)
        return True

    def get_github_sources(self, kb_name):
        """Return all GitHub sources registered for a KB."""
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")
        metadata_file = self.base_dir / kb_name / "metadata.json"
        metadata = read_library_metadata(metadata_file)
        return metadata.get("github_sources", [])

    def update_github_source_state(self, kb_name, source_id, **fields):
        """Persist sync state fields into a GitHub source entry."""
        if kb_name not in self.list_knowledge_bases():
            raise ValueError(f"Knowledge base not found: {kb_name}")
        metadata_file = self.base_dir / kb_name / "metadata.json"
        with shared_path_lock(metadata_file):
            metadata = read_library_metadata(metadata_file)
            sources = metadata.get("github_sources", [])
            for src in sources:
                if src.get("id") == source_id:
                    src.update(fields)
                    atomic_write_json(metadata_file, metadata)
                    return

    def get_all_github_sources(self):
        """Scan every KB and return (kb_name, source_dict) pairs."""
        result = []
        for kb_name in self.list_knowledge_bases():
            try:
                for src in self.get_github_sources(kb_name):
                    result.append((kb_name, src))
            except MetadataReadError:
                logger.warning(
                    "Skipping GitHub sources in KB '%s' because its metadata is unreadable",
                    kb_name,
                    exc_info=True,
                )
        return result


def main():
    """Command-line interface for knowledge base manager"""
    import argparse

    parser = argparse.ArgumentParser(description="Knowledge Base Manager")
    parser.add_argument(
        "--base-dir", default="./knowledge_bases", help="Base directory for knowledge bases"
    )

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # List command
    subparsers.add_parser("list", help="List all knowledge bases")

    # Info command
    info_parser = subparsers.add_parser("info", help="Show knowledge base information")
    info_parser.add_argument(
        "name", nargs="?", help="Knowledge base name (default if not specified)"
    )

    # Set default command
    default_parser = subparsers.add_parser("set-default", help="Set default knowledge base")
    default_parser.add_argument("name", help="Knowledge base name")

    # Delete command
    delete_parser = subparsers.add_parser("delete", help="Delete a knowledge base")
    delete_parser.add_argument("name", help="Knowledge base name")
    delete_parser.add_argument("--force", action="store_true", help="Skip confirmation")

    args = parser.parse_args()

    manager = KnowledgeBaseManager(args.base_dir)

    if args.command == "list":
        kb_list = manager.list_knowledge_bases()
        default_kb = manager.get_default()

        print("\nAvailable Knowledge Bases:")
        print("=" * 60)
        if not kb_list:
            print("No knowledge bases found")
        else:
            for kb_name in kb_list:
                default_marker = " (default)" if kb_name == default_kb else ""
                print(f"  • {kb_name}{default_marker}")
        print()

    elif args.command == "info":
        try:
            info = manager.get_info(args.name)

            print("\nKnowledge Base Information:")
            print("=" * 60)
            print(f"Name: {info['name']}")
            print(f"Path: {info['path']}")
            print(f"Default: {'Yes' if info['is_default'] else 'No'}")

            if info.get("metadata"):
                print("\nMetadata:")
                for key, value in info["metadata"].items():
                    print(f"  {key}: {value}")

            print("\nStatistics:")
            stats = info["statistics"]
            print(f"  Raw documents: {stats['raw_documents']}")
            print(f"  Images: {stats['images']}")
            print(f"  Content lists: {stats['content_lists']}")
            print(f"  RAG initialized: {'Yes' if stats['rag_initialized'] else 'No'}")

            if "rag" in stats:
                print("\n  RAG Statistics:")
                for key, value in stats["rag"].items():
                    print(f"    {key}: {value}")

            print()
        except Exception as e:
            print(f"Error: {e!s}")

    elif args.command == "set-default":
        try:
            manager.set_default(args.name)
            print(f"✓ Set '{args.name}' as default knowledge base")
        except Exception as e:
            print(f"Error: {e!s}")

    elif args.command == "delete":
        try:
            success = manager.delete_knowledge_base(args.name, confirm=args.force)
            if success:
                print(f"✓ Deleted knowledge base '{args.name}'")
        except Exception as e:
            print(f"Error: {e!s}")

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
