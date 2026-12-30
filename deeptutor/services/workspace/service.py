# Modified by the Gradus project, 2026.
"""Default account runtime files, confinement, and immutable delivery."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import socket
import sqlite3
import tempfile
from typing import Any, Iterable, Mapping
from urllib.parse import quote
import uuid

from deeptutor.access.account import get_current_user
from deeptutor.core.context import WorkspaceRuntimeContext
from deeptutor.multi_user.paths import get_account_path_service as get_path_service
from deeptutor.services.settings.interface_settings import atomic_update
from deeptutor.services.workspace.models import (
    WorkspaceBinding,
    WorkspaceError,
    WorkspaceItem,
)
from deeptutor.utils.file_types import FileTypeRouter
from deeptutor.utils.secret_files import ensure_private_directory

_INTERNAL_DIR = ".deeptutor"
_MAX_SEARCH_SCAN_ENTRIES = 10_000
_SAFE_COMPONENT = re.compile(r"[^A-Za-z0-9._-]+")




def _safe_component(value: str, fallback: str) -> str:
    cleaned = _SAFE_COMPONENT.sub("_", str(value or "").strip()).strip("._")
    return cleaned[:120] or fallback


def _workspace_id(user_id: str, root: Path) -> str:
    value = f"deeptutor-workspace:{user_id}:{root}"
    return f"ws_{uuid.uuid5(uuid.NAMESPACE_URL, value).hex}"


def _workspace_item_id(workspace_id: str, relative_path: str, sha256: str) -> str:
    """Stable id for one path+content version.

    Exec tools rescan their shared turn directory after each command. Reusing
    the id prevents the same unchanged file from producing duplicate cards,
    while a changed file necessarily receives a new immutable snapshot id.
    """
    value = f"deeptutor-workspace-item:{workspace_id}:{relative_path}:{sha256}"
    return f"wsi_{uuid.uuid5(uuid.NAMESPACE_URL, value).hex}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _normalise_relative(path: str) -> str:
    raw = str(path or "").strip().replace("\\", "/")
    candidate = PurePosixPath(raw)
    if not raw or candidate.is_absolute() or "\x00" in raw:
        raise WorkspaceError("Workspace paths must be non-empty relative paths.")
    parts = tuple(part for part in candidate.parts if part not in {"", "."})
    if not parts or any(part == ".." for part in parts):
        raise WorkspaceError("Workspace paths cannot leave the workspace.")
    return PurePosixPath(*parts).as_posix()


class ContentWorkspaceService:
    """Confine runtime files to the account default directory."""

    def _default_root(self) -> Path:
        return get_path_service().get_workspace_dir().resolve()

    def _catalog_file(self) -> Path:
        return get_path_service().get_runtime_state_dir() / "workspaces.sqlite3"

    @contextmanager
    def _catalog_connection(self):
        """Provide the maintenance catalog connection used by session locks."""
        path = self._catalog_file()
        ensure_private_directory(path.parent)
        connection = sqlite3.connect(path, timeout=30)
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS metadata "
                "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            with connection:
                yield connection
        finally:
            connection.close()

    def assert_available(self) -> None:
        return

    @contextmanager
    def maintenance(self):
        token = {"id": uuid.uuid4().hex, "pid": os.getpid(), "host": socket.gethostname()}
        with self._catalog_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute(
                "SELECT value FROM metadata WHERE key = 'maintenance'"
            ).fetchone():
                raise WorkspaceError("Another workspace maintenance operation is running.")
            connection.execute(
                "INSERT INTO metadata VALUES ('maintenance', ?)", (json.dumps(token),)
            )
        try:
            yield
        finally:
            with self._catalog_connection() as connection:
                connection.execute(
                    "DELETE FROM metadata WHERE key = 'maintenance' AND value = ?",
                    (json.dumps(token),),
                )




    @staticmethod
    def security_level() -> str:
        from deeptutor.services.sandbox.config import SandboxSettings, build_backend
        from deeptutor.services.sandbox.spec import IsolationLevel

        backend = build_backend(SandboxSettings.from_env())
        if backend is None:
            return "off"
        return "hard" if backend.level is IsolationLevel.SYSTEM else "best_effort"


    def _binding(self, root: Path, *, is_default: bool, locked: bool = False) -> WorkspaceBinding:
        user = get_current_user()
        return WorkspaceBinding(
            workspace_id=_workspace_id(user.id, root),
            root=root,
            display_name=root.name or str(root),
            is_default=is_default,
            locked=locked,
        )

    def default_binding(self) -> WorkspaceBinding:
        root = self._default_root()
        return self._binding(root, is_default=True)

    def current_binding(self, *, ensure_output: bool = False) -> WorkspaceBinding:
        """Return the account's default runtime file directory."""
        binding = self.default_binding()
        if ensure_output:
            self._ensure_ready(binding)
        return binding

    def binding_by_id(self, workspace_id: str) -> WorkspaceBinding:
        """Resolve only the current account's default runtime binding."""
        binding = self.default_binding()
        if workspace_id != binding.workspace_id:
            raise WorkspaceError("The runtime directory is unavailable for this account.")
        return binding




    def _ensure_ready(self, binding: WorkspaceBinding) -> None:
        root = binding.root
        if binding.is_default:
            try:
                ensure_private_directory(root)
            except OSError as exc:
                raise WorkspaceError("The runtime directory could not be created.") from exc
        elif not root.exists() or not root.is_dir():
            raise WorkspaceError("The runtime directory does not exist.")
        if not os.access(root, os.R_OK):
            raise WorkspaceError("The selected workspace folder is not readable.")
        output = root / "outputs"
        try:
            output.mkdir(parents=True, exist_ok=True)
            resolved_output = output.resolve()
            resolved_output.relative_to(root)
            probe = output / f".deeptutor-write-probe-{uuid.uuid4().hex}"
            probe.touch(exist_ok=False)
            probe.unlink()
        except ValueError as exc:
            raise WorkspaceError("The workspace outputs folder leaves the workspace.") from exc
        except OSError as exc:
            raise WorkspaceError("The workspace outputs folder is not writable.") from exc




    def create_runtime_context(
        self,
        *,
        capability: str,
        session_id: str,
        turn_id: str,
        workspace_id: str | None = None,
        instructions: str | None = None,
    ) -> WorkspaceRuntimeContext:
        binding = self.binding_by_id(workspace_id) if workspace_id else self.default_binding()
        self._ensure_ready(binding)
        logical = PurePosixPath(
            "outputs",
            _safe_component(capability, "chat"),
            (
                _safe_component(session_id, "direct")
                if _safe_component(session_id, "direct") == session_id
                else f"{_safe_component(session_id, 'direct')}_{hashlib.sha256(session_id.encode()).hexdigest()[:12]}"
            ),
            _safe_component(turn_id, "turn"),
        ).as_posix()
        output = self.resolve(binding, logical, write=True)
        output.mkdir(parents=True, exist_ok=True)
        return WorkspaceRuntimeContext(
            workspace_id=binding.workspace_id,
            root=str(binding.root),
            output_dir=str(output),
            logical_output_dir=logical,
            security_level=self.security_level(),
            instructions=instructions or "",
        )

    def resolve(
        self, binding: WorkspaceBinding, relative_path: str, *, write: bool = False
    ) -> Path:
        relative = _normalise_relative(relative_path)
        if write and PurePosixPath(relative).parts[0] != "outputs":
            raise WorkspaceError("Writes outside outputs require an explicit user grant.")
        candidate = (binding.root / Path(*PurePosixPath(relative).parts)).resolve()
        try:
            candidate.relative_to(binding.root)
        except ValueError as exc:
            raise WorkspaceError("The path leaves the selected workspace.") from exc
        return candidate

    def relative_path(self, binding: WorkspaceBinding, path: str | Path) -> str:
        candidate = Path(path).resolve()
        try:
            relative = candidate.relative_to(binding.root)
        except ValueError as exc:
            raise WorkspaceError("The path is outside the selected workspace.") from exc
        return PurePosixPath(*relative.parts).as_posix()

    @staticmethod
    def _assert_no_symlink_components(
        binding: WorkspaceBinding, relative_path: str, *, operation: str
    ) -> None:
        cursor = binding.root
        for part in PurePosixPath(relative_path).parts:
            cursor /= part
            if cursor.is_symlink():
                raise WorkspaceError(f"The {operation} path cannot contain symbolic links.")

    @staticmethod
    def _presentation_root(binding: WorkspaceBinding, *, create: bool = False) -> Path:
        """Return private snapshot storage for one user-scoped workspace id."""

        if not re.fullmatch(r"ws_[0-9a-f]{32}", binding.workspace_id):
            raise WorkspaceError("Invalid workspace id.")
        from deeptutor.services.path_service import get_path_service as get_scoped_paths
        from deeptutor.services.workspace.context import current_workspace_id

        base = (
            get_scoped_paths().get_workspace_dir()
            if current_workspace_id()
            else get_path_service().get_runtime_state_dir()
        )
        presentations = base / "workspace_presentations"
        root = presentations / binding.workspace_id
        if create:
            for candidate in (base, presentations, root):
                if candidate.is_symlink():
                    raise WorkspaceError(
                        "The private workspace presentation path cannot contain symbolic links."
                    )
                ensure_private_directory(candidate)
        try:
            root.resolve().relative_to(base.resolve())
        except ValueError as exc:
            raise WorkspaceError("The private workspace presentation path is invalid.") from exc
        return root

    @staticmethod
    def _walk_workspace(
        binding: WorkspaceBinding,
        base: Path,
        *,
        max_depth: int | None,
        max_entries: int,
    ) -> tuple[list[Path], bool]:
        """Walk without following symlinks and stop at a hard scan budget."""

        budget = max(1, int(max_entries))
        queue: deque[tuple[Path, int]] = deque([(base, 0)])
        candidates: list[Path] = []
        truncated = False
        while queue:
            directory, directory_depth = queue.popleft()
            try:
                entries = os.scandir(directory)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    if entry.name == _INTERNAL_DIR or entry.is_symlink():
                        continue
                    candidate = Path(entry.path)
                    try:
                        candidate.resolve().relative_to(binding.root)
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except (OSError, ValueError):
                        continue
                    if len(candidates) >= budget:
                        truncated = True
                        queue.clear()
                        break
                    candidates.append(candidate)
                    candidate_depth = directory_depth + 1
                    if is_dir and (max_depth is None or candidate_depth < max_depth):
                        queue.append((candidate, candidate_depth))
        return candidates, truncated

    def list_entries_page(
        self,
        binding: WorkspaceBinding,
        path: str = ".",
        *,
        depth: int = 1,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Return bounded directory rows plus explicit scan status."""

        if (
            path not in {"", "."}
            and _INTERNAL_DIR in PurePosixPath(_normalise_relative(path)).parts
        ):
            raise WorkspaceError("DeepTutor's internal workspace files are not listable.")
        base = binding.root if path in {"", "."} else self.resolve(binding, path)
        if not base.is_dir():
            raise WorkspaceError("The requested workspace path is not a directory.")
        max_depth = max(1, min(int(depth), 5))
        max_items = max(1, min(int(limit), 1000))
        candidates, truncated = self._walk_workspace(
            binding,
            base,
            max_depth=max_depth,
            max_entries=max_items,
        )
        rows: list[dict[str, Any]] = []
        for candidate in candidates:
            try:
                stat = candidate.stat()
                is_dir = candidate.is_dir()
            except OSError:
                continue
            rows.append(
                {
                    "path": self.relative_path(binding, candidate),
                    "name": candidate.name,
                    "kind": "directory" if is_dir else "file",
                    "size_bytes": stat.st_size if not is_dir else None,
                    "modified_at": stat.st_mtime,
                }
            )
        return {
            "entries": rows,
            "scanned_entries": len(candidates),
            "truncated": truncated,
        }

    def list_entries(
        self,
        binding: WorkspaceBinding,
        path: str = ".",
        *,
        depth: int = 1,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        page = self.list_entries_page(
            binding,
            path,
            depth=depth,
            limit=limit,
        )
        return list(page["entries"])

    def readable_file(self, binding: WorkspaceBinding, path: str) -> Path:
        """The file at ``path``, unless it is one a turn may not read."""
        candidate = self.resolve(binding, path)
        if not candidate.is_file():
            raise WorkspaceError("The requested workspace path is not a file.")
        if _INTERNAL_DIR in PurePosixPath(_normalise_relative(path)).parts:
            raise WorkspaceError("DeepTutor's internal workspace files are not readable.")
        return candidate

    def read_text(
        self,
        binding: WorkspaceBinding,
        path: str,
        *,
        offset: int = 0,
        limit: int = 20_000,
    ) -> dict[str, Any]:
        candidate = self.readable_file(binding, path)
        start = max(0, int(offset))
        max_chars = max(1, min(int(limit), 100_000))
        try:
            skipped = 0
            total = 0
            with candidate.open("r", encoding="utf-8") as handle:
                while skipped < start:
                    chunk = handle.read(min(64 * 1024, start - skipped))
                    if not chunk:
                        break
                    skipped += len(chunk)
                page_with_probe = handle.read(max_chars + 1)
                page = page_with_probe[:max_chars]
                total = skipped + len(page_with_probe)
                while chunk := handle.read(64 * 1024):
                    total += len(chunk)
        except (OSError, UnicodeDecodeError) as exc:
            raise WorkspaceError("This file could not be read as UTF-8 text.") from exc
        return {
            "path": self.relative_path(binding, candidate),
            "content": page,
            "offset": start,
            "truncated": skipped + len(page) < total,
            "total_chars": total,
        }

    def search(
        self,
        binding: WorkspaceBinding,
        query: str,
        *,
        path: str = ".",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        return list(self.search_page(binding, query, path=path, limit=limit)["matches"])

    def search_page(
        self,
        binding: WorkspaceBinding,
        query: str,
        *,
        path: str = ".",
        limit: int = 50,
    ) -> dict[str, Any]:
        """Search within a hard traversal budget and report partial results."""

        needle = str(query or "").strip()
        if not needle:
            raise WorkspaceError("workspace_search requires a non-empty query.")
        if (
            path not in {"", "."}
            and _INTERNAL_DIR in PurePosixPath(_normalise_relative(path)).parts
        ):
            raise WorkspaceError("DeepTutor's internal workspace files are not searchable.")
        base = binding.root if path in {"", "."} else self.resolve(binding, path)
        if not base.is_dir():
            raise WorkspaceError("The requested workspace path is not a directory.")
        rows: list[dict[str, Any]] = []
        lowered = needle.lower()
        max_matches = max(1, min(int(limit), 200))
        candidates, traversal_truncated = self._walk_workspace(
            binding,
            base,
            max_depth=None,
            max_entries=_MAX_SEARCH_SCAN_ENTRIES,
        )
        scanned_entries = 0
        stopped_for_matches = False
        for candidate in candidates:
            scanned_entries += 1
            if not candidate.is_file():
                continue
            try:
                relative = self.relative_path(binding, candidate)
                size = candidate.stat().st_size
            except (OSError, WorkspaceError):
                continue
            if lowered in candidate.name.lower():
                rows.append({"path": relative, "line": None, "preview": candidate.name})
            elif size <= 2_000_000:
                try:
                    for line_no, line in enumerate(
                        candidate.read_text(encoding="utf-8").splitlines(), start=1
                    ):
                        if lowered in line.lower():
                            rows.append({"path": relative, "line": line_no, "preview": line[:500]})
                            break
                except (OSError, UnicodeDecodeError):
                    pass
            if len(rows) >= max_matches:
                stopped_for_matches = scanned_entries < len(candidates)
                break
        return {
            "matches": rows,
            "scanned_entries": scanned_entries,
            "truncated": traversal_truncated or stopped_for_matches,
        }

    def publish(
        self,
        binding: WorkspaceBinding,
        items: Iterable[Mapping[str, Any]],
    ) -> list[WorkspaceItem]:
        from deeptutor.services.workspace.context import current_workspace_id, workspace_url

        prepared: list[tuple[Mapping[str, Any], str, Path]] = []
        for raw in items:
            relative = _normalise_relative(str(raw.get("path") or ""))
            if _INTERNAL_DIR in PurePosixPath(relative).parts:
                raise WorkspaceError("DeepTutor's internal workspace files cannot be presented.")
            source = self.resolve(binding, relative)
            if not source.is_file():
                raise WorkspaceError(f"Workspace item is not a file: {relative}")
            prepared.append((raw, relative, source))
        if not prepared:
            raise WorkspaceError("workspace_present requires at least one file.")

        root = self._presentation_root(binding, create=True)
        blobs = root / "blobs"
        manifests = root / "items"
        for directory in (blobs, manifests):
            if directory.is_symlink():
                raise WorkspaceError(
                    "The private workspace presentation path cannot contain symbolic links."
                )
            ensure_private_directory(directory)
        published: list[WorkspaceItem] = []
        for raw, relative, source in prepared:
            digest = hashlib.sha256()
            fd, temp_name = tempfile.mkstemp(prefix=".publish-", dir=blobs)
            size = 0
            try:
                with os.fdopen(fd, "wb") as target, source.open("rb") as handle:
                    while chunk := handle.read(1024 * 1024):
                        target.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                    target.flush()
                    os.fsync(target.fileno())
                sha256 = digest.hexdigest()
                blob = blobs / sha256
                if blob.exists():
                    Path(temp_name).unlink(missing_ok=True)
                else:
                    os.replace(temp_name, blob)
            finally:
                Path(temp_name).unlink(missing_ok=True)

            item_id = _workspace_item_id(binding.workspace_id, relative, sha256)
            mime_type = FileTypeRouter.mime_type_for(source.name)
            item = WorkspaceItem(
                workspace_id=binding.workspace_id,
                workspace_item_id=item_id,
                relative_path=relative,
                filename=source.name,
                mime_type=mime_type,
                size_bytes=size,
                sha256=sha256,
                url=workspace_url(
                    f"/files/workspace-items/{quote(binding.workspace_id, safe='')}/"
                    f"{quote(item_id, safe='')}"
                ),
                title=str(raw.get("title") or "")[:200],
                caption=str(raw.get("caption") or "")[:1000],
                generated=relative.startswith("outputs/"),
                data_workspace_id=current_workspace_id(),
            )
            manifest = manifests / f"{item_id}.json"
            payload = item.to_dict()
            atomic_update(manifest, lambda _stored: payload)
            published.append(item)
        return published

    def validate_export(
        self,
        binding: WorkspaceBinding,
        *,
        source_path: str,
        destination_path: str,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Validate one exact outputs → workspace copy without mutating state."""
        source_relative = _normalise_relative(source_path)
        destination_relative = _normalise_relative(destination_path)
        if PurePosixPath(source_relative).parts[0] != "outputs":
            raise WorkspaceError("Only files produced under outputs can be exported.")
        if PurePosixPath(destination_relative).parts[0] == "outputs":
            raise WorkspaceError("Files already under outputs do not need export authorization.")
        if _INTERNAL_DIR in PurePosixPath(destination_relative).parts:
            raise WorkspaceError("DeepTutor's internal workspace files cannot be overwritten.")
        self._assert_no_symlink_components(
            binding, destination_relative, operation="export destination"
        )
        source = self.resolve(binding, source_relative)
        destination = self.resolve(binding, destination_relative)
        if not source.is_file():
            raise WorkspaceError(f"Export source is not a file: {source_relative}")
        if destination.exists() and destination.is_dir():
            raise WorkspaceError("The export destination is a directory.")
        if destination.exists() and not overwrite:
            raise WorkspaceError(
                "The export destination already exists; an overwrite request is required."
            )
        return {
            "workspace_id": binding.workspace_id,
            "source_path": source_relative,
            "destination_path": destination_relative,
            "overwrite": bool(overwrite),
            "size_bytes": source.stat().st_size,
            "sha256": _sha256_file(source),
        }

    def export_once(
        self,
        binding: WorkspaceBinding,
        *,
        source_path: str,
        destination_path: str,
        overwrite: bool = False,
        expected_sha256: str = "",
    ) -> dict[str, Any]:
        """Perform one previously approved, exact copy inside the workspace."""
        request = self.validate_export(
            binding,
            source_path=source_path,
            destination_path=destination_path,
            overwrite=overwrite,
        )
        if expected_sha256 and request["sha256"] != expected_sha256:
            raise WorkspaceError("The export source changed after authorization was requested.")
        source = self.resolve(binding, request["source_path"])
        destination = self.resolve(binding, request["destination_path"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Re-resolve after mkdir so a pre-existing symlink in the requested
        # parent chain cannot redirect the authorized write out of workspace.
        self._assert_no_symlink_components(
            binding, request["destination_path"], operation="export destination"
        )
        destination = self.resolve(binding, request["destination_path"])
        fd, temp_name = tempfile.mkstemp(prefix=".deeptutor-export-", dir=destination.parent)
        os.close(fd)
        temporary = Path(temp_name)
        try:
            shutil.copyfile(source, temporary)
            if expected_sha256 and _sha256_file(temporary) != expected_sha256:
                raise WorkspaceError("The export source changed while it was being copied.")
            if not overwrite and destination.exists():
                raise WorkspaceError("The export destination was created before the copy.")
            os.replace(temporary, destination)
        except OSError as exc:
            raise WorkspaceError("The approved workspace export could not be written.") from exc
        finally:
            temporary.unlink(missing_ok=True)
        return request

    def resolve_published_item(
        self, workspace_id: str, workspace_item_id: str
    ) -> tuple[Path, WorkspaceItem]:
        if not re.fullmatch(r"wsi_[0-9a-f]{32}", workspace_item_id):
            raise WorkspaceError("Invalid workspace item id.")
        binding = self.binding_by_id(workspace_id)
        root = self._presentation_root(binding)
        for directory in (root / "items", root / "blobs"):
            if directory.is_symlink():
                raise WorkspaceError(
                    "The private workspace presentation path cannot contain symbolic links."
                )
        manifest_path = root / "items" / f"{workspace_item_id}.json"
        try:
            payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            item = WorkspaceItem(**payload)
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            raise WorkspaceError("The presented workspace item is unavailable.") from exc
        if item.workspace_id != workspace_id or item.workspace_item_id != workspace_item_id:
            raise WorkspaceError("The workspace item manifest is invalid.")
        from deeptutor.services.workspace.context import current_workspace_id, get_workspace_scope

        if get_workspace_scope() is not None and item.data_workspace_id != current_workspace_id():
            raise WorkspaceError("The presented item belongs to another workspace.")
        blob = (root / "blobs" / item.sha256).resolve()
        try:
            blob.relative_to(root.resolve())
        except ValueError as exc:
            raise WorkspaceError("The workspace item path is invalid.") from exc
        if not blob.is_file():
            raise WorkspaceError("The presented workspace item is unavailable.")
        return blob, item


_service = ContentWorkspaceService()


def get_content_workspace_service() -> ContentWorkspaceService:
    return _service


__all__ = [
    "ContentWorkspaceService",
    "WorkspaceBinding",
    "WorkspaceError",
    "WorkspaceItem",
    "get_content_workspace_service",
]
