"""What a reader may see of a knowledge-base record and of its background tasks.

Library access is decided elsewhere (``multi_user.knowledge_access``); this
module only trims a record of a library the reader may already open.  Admins
keep every field.  A non-admin reading a library shared with them, by the
administrators or by another account, gets no failure
text, provider paths, server addresses, index storage paths, task ids or parser
device settings.  The owner of a private library still sees their own
diagnostics, because they only describe that owner's library.

Task logs follow the same boundary: a background task is bound to the account
that started it and to the library it writes, and only an admin or that owner
may stream it further.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
import re
from typing import Any

from deeptutor.core.errors import AccessError


class KbRecordView:
    """Serialises one knowledge-base record for one reader of one library."""

    #: metadata keys a non-admin reader of a shared library does not receive
    HIDDEN_METADATA: frozenset[str] = frozenset(
        {
            "last_error",
            "last_error_at",
            "external_path",
            "vault_path",
            "db_path",
            "server_url",
        }
    )
    #: statistics keys hidden: version entries carry absolute storage paths and provider errors
    HIDDEN_STATISTICS: frozenset[str] = frozenset({"index_versions"})
    #: readiness keys hidden: the parser message and the indexer device describe the host
    HIDDEN_READINESS: frozenset[str] = frozenset({"reason", "message", "mode", "device"})
    #: progress keys a non-admin reader of a shared library receives
    PROGRESS_FIELDS: tuple[str, ...] = (
        "stage",
        "message",
        "percent",
        "progress_percent",
        "current",
        "total",
        "timestamp",
        "indexed_count",
        "index_changed",
        "index_action",
        "retryable",
    )
    #: indexing-run keys hidden: task identity, process ownership and storage paths
    HIDDEN_RUN_FIELDS: frozenset[str] = frozenset(
        {
            "task_id",
            "previous_task_id",
            "pid",
            "process_started_at",
            "candidate_storage",
            "sources",
            "error",
            # Free-form producer text: secret-redacted upstream, but it still
            # quotes absolute paths and provider messages.
            "activity",
        }
    )
    #: indexing-run document keys hidden: failure reasons and raw exception text
    HIDDEN_RUN_DOCUMENT_FIELDS: frozenset[str] = frozenset({"reason", "detail"})
    GENERIC_PROGRESS_ERROR = "Indexing failed. Ask an administrator to check the server logs."
    GENERIC_PROGRESS_MESSAGE = "Indexing in progress."
    GENERIC_LINK_ERROR = (
        "This folder cannot be linked. Ask an administrator to check the server logs."
    )
    GENERIC_PREVIEW_ERROR = "This document could not be read as text."
    GENERIC_CATALOG_ERROR = (
        "This book catalog could not be built. Ask an administrator to check the server logs."
    )
    _SAFE_ERROR_CODE = re.compile(r"^[a-z0-9_]{1,64}$")
    #: an i18next template placeholder, e.g. ``{{count}}``
    _PLACEHOLDER = re.compile(r"\{\{[A-Za-z_][A-Za-z0-9_]{0,31}\}\}")
    _PARAM_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
    #: text that names a location outside the library (host path, URL, traversal)
    _LOCATION = re.compile(
        r"(?:^|\s)/\S"  # absolute POSIX path
        r"|^[A-Za-z]:[\\/]"  # Windows drive
        r"|\.\.(?:[/\\]|$)"  # parent traversal
        r"|\\\\"  # UNC or Windows separators
        r"|://"  # URL
        r"|~[/\\]"  # home-relative path
    )
    #: parameter names that carry failure text or storage locations
    _UNSAFE_PARAMS: frozenset[str] = frozenset(
        {
            "error",
            "detail",
            "reason",
            "message",
            "traceback",
            "exception",
            "path",
            "file_path",
            "storage_path",
            "external_path",
            "vault_path",
            "db_path",
            "server_url",
        }
    )
    MAX_TEMPLATE_CHARS = 200
    MAX_PARAM_CHARS = 160
    MAX_PARAMS = 8

    def __init__(self, *, redact: bool) -> None:
        self.redact = bool(redact)

    @classmethod
    def is_admin_reader(cls, user: Any = None) -> bool:
        """Fail closed: a user object without the flag is treated as a non-admin."""
        if user is None:
            from deeptutor.access.account import get_current_user

            user = get_current_user()
        return getattr(user, "is_admin", False) is True

    @classmethod
    def for_resource(cls, resource: Any) -> KbRecordView:
        """``resource`` is the ``KnowledgeResource`` the route already resolved."""
        shared = getattr(resource, "source", "") == "admin" or getattr(resource, "assigned", False)
        return cls(redact=not cls.is_admin_reader() and bool(shared))

    def info(self, info: Mapping[str, Any]) -> dict[str, Any]:
        """A ``KnowledgeBaseManager.get_info`` record for this reader."""
        result = deepcopy(dict(info))
        if not self.redact:
            return result
        result["path"] = None
        metadata = result.get("metadata")
        if isinstance(metadata, Mapping):
            result["metadata"] = {
                key: deepcopy(value)
                for key, value in metadata.items()
                if key not in self.HIDDEN_METADATA
            }
        statistics = result.get("statistics")
        if isinstance(statistics, Mapping):
            trimmed = {
                key: deepcopy(value)
                for key, value in statistics.items()
                if key not in self.HIDDEN_STATISTICS
            }
            if "progress" in trimmed:
                trimmed["progress"] = self.progress(trimmed["progress"])
            result["statistics"] = trimmed
        if "progress" in result:
            result["progress"] = self.progress(result["progress"])
        return result

    def progress(self, progress: Any) -> dict[str, Any] | None:
        """A progress snapshot without error text, file names or task identity."""
        if not isinstance(progress, Mapping):
            return None
        if not self.redact:
            return deepcopy(dict(progress))
        item: dict[str, Any] = {
            key: deepcopy(progress[key]) for key in self.PROGRESS_FIELDS if key in progress
        }
        code = progress.get("error_code")
        if isinstance(code, str) and self._SAFE_ERROR_CODE.match(code):
            item["error_code"] = code
        failed = str(progress.get("stage") or "") == "error"
        template, params = (None, None) if failed else self.translation(progress)
        if template is not None:
            item["message_key"] = template
            item["message_params"] = params
        message = item.get("message")
        if failed:
            item["message"] = self.GENERIC_PROGRESS_ERROR
        elif isinstance(message, str) and not self.safe_text(message):
            # A producer may format its own line instead of using the template.
            item["message"] = (
                self.render(template, params)
                if template is not None
                else self.GENERIC_PROGRESS_MESSAGE
            )
        return item

    @classmethod
    def safe_text(cls, text: Any) -> bool:
        """Whether ``text`` is a short single line naming no host location.

        A document name relative to the library (``chapter1/book.pdf``) passes:
        a reader of that library can already list it.  An absolute path, a URL,
        a Windows/UNC path or a traversal does not.
        """
        if not isinstance(text, str) or not text or len(text) > cls.MAX_PARAM_CHARS:
            return False
        if any(ord(character) < 32 for character in text):
            return False
        return cls._LOCATION.search(text) is None

    @classmethod
    def translation(cls, progress: Mapping[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
        """The ``message_key``/``message_params`` pair a shared reader may keep.

        Learners still get translated progress lines, so a well-formed English
        template with scalar, location-free parameters survives.  Anything that
        could carry failure text or a host path drops the whole pair.
        """
        template = progress.get("message_key")
        if not isinstance(template, str) or not 0 < len(template) <= cls.MAX_TEMPLATE_CHARS:
            return None, None
        if any(ord(character) < 32 for character in template):
            return None, None
        remainder = cls._PLACEHOLDER.sub("", template)
        if "{" in remainder or "}" in remainder or cls._LOCATION.search(remainder):
            return None, None
        raw_params = progress.get("message_params")
        if raw_params is None:
            return template, {}
        if not isinstance(raw_params, Mapping) or len(raw_params) > cls.MAX_PARAMS:
            return None, None
        params: dict[str, Any] = {}
        for name, value in raw_params.items():
            if not isinstance(name, str) or not cls._PARAM_NAME.match(name):
                return None, None
            if name in cls._UNSAFE_PARAMS:
                return None, None
            if isinstance(value, str):
                if not cls.safe_text(value):
                    return None, None
            elif not isinstance(value, (int, float, bool)) and value is not None:
                return None, None
            params[name] = deepcopy(value)
        return template, params

    @staticmethod
    def render(template: str, params: Mapping[str, Any] | None) -> str:
        """The English fallback for a template the reader is allowed to see."""
        text = template
        for name, value in (params or {}).items():
            text = text.replace("{{" + name + "}}", str(value))
        return text

    def readiness(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Parser readiness without the host-facing reason, message or device."""
        result = deepcopy(dict(payload))
        if not self.redact:
            return result
        return {key: value for key, value in result.items() if key not in self.HIDDEN_READINESS}

    def indexing_run(self, run: Any) -> dict[str, Any] | None:
        """A durable indexing journal without task identity or failure paths."""
        if not isinstance(run, Mapping):
            return None
        result = deepcopy(dict(run))
        if not self.redact:
            return result
        result = {key: value for key, value in result.items() if key not in self.HIDDEN_RUN_FIELDS}
        documents = result.get("documents")
        if isinstance(documents, Mapping):
            result["documents"] = {
                name: {
                    key: deepcopy(value)
                    for key, value in document.items()
                    if key not in self.HIDDEN_RUN_DOCUMENT_FIELDS
                }
                if isinstance(document, Mapping)
                else deepcopy(document)
                for name, document in documents.items()
            }
        return result

    @classmethod
    def health_summary(cls, payload: Mapping[str, Any]) -> dict[str, Any]:
        """The part of the health probe a non-admin may see: status and counts."""
        return {
            "status": str(payload.get("status") or "ok"),
            "knowledge_bases_count": int(payload.get("knowledge_bases_count") or 0),
        }

    def linked_folder(self, folder: Mapping[str, Any]) -> dict[str, Any]:
        """A linked-folder row: a shared reader gets the folder name, not its path."""
        result = deepcopy(dict(folder))
        if not self.redact:
            return result
        path = str(result.get("path") or "")
        result["path"] = Path(path).name if path else ""
        return result

    def folder_probe(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """A link probe verdict without the host path or the failure text."""
        result = deepcopy(dict(payload))
        if not self.redact:
            return result
        if "external_path" in result:
            result["external_path"] = ""
        if result.get("error"):
            result["error"] = self.GENERIC_LINK_ERROR
        return result


class KnowledgeTaskScope:
    """Which account and library a knowledge-base background task belongs to.

    The API adapter stores the scope this class builds in its task metadata and
    hands it back for ``allows``; the service itself never imports an adapter.
    A task without a binding is readable by admins only; every other reader is
    refused, never guessed at.
    """

    METADATA_KEY = "knowledge_task_scope"

    @classmethod
    def build(
        cls,
        *,
        owner_id: str,
        kb_reference: str,
        kb_dir: Path,
        source: str,
    ) -> dict[str, str]:
        """The scope record for one task, ready for the adapter to persist."""
        return {
            "owner_id": str(owner_id),
            "kb_reference": str(kb_reference),
            "kb_dir": str(Path(kb_dir).resolve()),
            "source": str(source),
        }

    @classmethod
    def for_request(cls, *, kb_name: str, base_dir: Path) -> dict[str, str] | None:
        """The scope of a task the current account starts against its own library.

        Returns ``None`` when no account is identified; the task then stays
        unbound, which only an admin may stream.
        """
        from deeptutor.access.account import get_current_user

        user = get_current_user()
        owner_id = str(getattr(user, "id", "") or "")
        if not owner_id:
            return None
        admin = getattr(user, "is_admin", False) is True
        return cls.build(
            owner_id=owner_id,
            kb_reference=f"{'admin' if admin else 'user'}:kb:{kb_name}",
            kb_dir=Path(base_dir) / kb_name,
            source="admin" if admin else "user",
        )

    @classmethod
    def allows(cls, scope: Mapping[str, Any] | None, *, user: Any) -> bool:
        """Whether ``user`` may read a task carrying ``scope``."""
        if KbRecordView.is_admin_reader(user):
            return True
        if not isinstance(scope, Mapping):
            return False
        owner_id = str(getattr(user, "id", "") or "")
        if not owner_id or str(scope.get("owner_id") or "") != owner_id:
            return False
        return cls._library_still_resolves(scope)

    @staticmethod
    def _library_still_resolves(scope: Mapping[str, Any]) -> bool:
        from deeptutor.access.knowledge import resolve_kb

        reference = str(scope.get("kb_reference") or "")
        expected = str(scope.get("kb_dir") or "")
        if not reference or not expected:
            return False
        try:
            resource = resolve_kb(reference)
            resolved = (Path(resource.base_dir) / resource.name).resolve()
        except (AccessError, OSError, ValueError):
            return False
        return str(resolved) == expected
