# Modified by the Gradus project, 2026.
"""Core sync logic: pull Markdown from a GitHub repo into a KB's raw/ dir."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

from deeptutor.knowledge.add_documents import DEFAULT_BASE_DIR
from deeptutor.knowledge.staging import deleted_files, non_colliding, refused_names
from deeptutor.services.github_source.client import (
    GitHubAPIError,
    GitHubClient,
)
from deeptutor.services.rag.linked_kb import is_administrator_store, storage_account_id

logger = logging.getLogger(__name__)

SYNC_INTERVAL_HOURS = 24
MARKDOWN_EXTENSIONS = (".md", ".markdown")


@dataclass
class SyncResult:
    ok: bool
    skipped: bool = False
    files_added: int = 0
    files_updated: int = 0
    files_removed: int = 0
    #: Raw-relative paths left alone because another account added them.
    files_kept: list[str] = field(default_factory=list)
    error: str = ""


class SourceMaterials:
    """What one source may change: the materials its own adder added.

    A source without a recorded adder is older than that record and counts as
    the library owner's, like a material without one.
    """

    def __init__(self, raw_dir: Path, base_dir: str | Path, added_by: str | None) -> None:
        self._raw_dir = raw_dir.resolve()
        self._owner = storage_account_id(base_dir)
        self._adder = added_by or self._owner
        self._written: list[str] = []
        self.kept: list[str] = []

    def may_change(self, path: Path) -> bool:
        """Whether the source may write or remove *path*; a refusal is remembered."""
        if not path.exists():
            return True
        rel = path.relative_to(self._raw_dir).as_posix()
        metadata_file = self._raw_dir.parent / "metadata.json"
        metadata = (
            json.loads(metadata_file.read_text(encoding="utf-8")) if metadata_file.exists() else {}
        )
        adder = metadata.get("adders", {}).get(rel, self._owner)
        if adder == self._adder or (adder is None and self._added_by_administrator()):
            return True
        self.kept.append(rel)
        return False

    def _added_by_administrator(self) -> bool:
        from deeptutor.access.account import Unauthenticated, resolve_user

        try:
            return resolve_user(self._adder).is_admin
        except Unauthenticated:
            return False

    def write(self, path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        self._written.append(path.relative_to(self._raw_dir).as_posix())

    def record(self) -> None:
        """Name the source's adder on the files written so far."""
        from deeptutor.services.rag.upload_submission import record_material_adders

        if self._written and self._adder:
            record_material_adders(self._raw_dir.parent, self._written, self._adder)
        self._written = []


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact_sync_error(exc: Exception) -> str:
    """Return a bounded sync error without credential-shaped values."""
    message = str(exc).strip() or type(exc).__name__

    def redact_url(match: re.Match[str]) -> str:
        try:
            parsed = urlsplit(match.group(0))
            host = parsed.hostname or ""
            if parsed.port is not None:
                host = f"{host}:{parsed.port}"
            return urlunsplit((parsed.scheme, host, parsed.path, "", ""))
        except ValueError:
            # Error strings are untrusted input too. A malformed bracket or port
            # must not make credential redaction mask the original sync failure.
            return "[redacted-url]"

    message = re.sub(r"https?://[^\s,;]+", redact_url, message)
    message = re.sub(r"\bsk-[A-Za-z0-9_-]{4,}\b", "[redacted]", message)
    message = re.sub(
        r"(?i)((?:api[_-]?key|authorization|token|password)\s*[:=]\s*)[^\s,;]+",
        r"\1[redacted]",
        message,
    )
    return message[:1000]


def _record_sync_failure(kb_name: str, source: dict, base_dir: str, error: str) -> None:
    try:
        from deeptutor.knowledge.manager import KnowledgeBaseManager

        KnowledgeBaseManager(base_dir=base_dir).update_github_source_state(
            kb_name=kb_name,
            source_id=source["id"],
            last_sync_status="error",
            last_sync_error=error,
        )
    except Exception:
        logger.warning("Could not persist GitHub sync failure status for '%s'", kb_name)


def _record_sync_success(
    kb_name: str,
    source: dict,
    base_dir: str,
    *,
    sha: str,
    files_synced: int | None = None,
) -> None:
    """Persist "GitHub was checked and the source is current".

    A same-SHA check is a successful sync that had nothing to transfer, so it
    owes the same freshness stamp as one that did: without it the hourly
    service read the source as stale forever and re-queried GitHub every
    cycle, and an error left by an earlier transient failure stayed on the
    source after a later check had confirmed it current (#1489). ``files_synced``
    is omitted on that path so the last real transfer's count survives.
    """
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    fields: dict = {} if files_synced is None else {"files_synced": files_synced}
    KnowledgeBaseManager(base_dir=base_dir).update_github_source_state(
        kb_name=kb_name,
        source_id=source["id"],
        last_synced_sha=sha,
        last_synced_at=_utcnow_iso(),
        last_sync_status="success",
        last_sync_error=None,
        **fields,
    )


def _record_stored_names(
    kb_name: str, source: dict, base_dir: str, stored_names: dict[str, str]
) -> None:
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    KnowledgeBaseManager(base_dir=base_dir).update_github_source_state(
        kb_name=kb_name, source_id=source["id"], stored_names=stored_names
    )


def _is_markdown(path: str) -> bool:
    return path.lower().endswith(MARKDOWN_EXTENSIONS)


def _raw_rel_path(github_path: str, path_prefix: str) -> str:
    prefix = path_prefix.strip("/")
    if prefix and github_path.startswith(prefix + "/"):
        return github_path[len(prefix) + 1 :]
    return github_path


def _contained_dest(raw_dir: Path, rel: str) -> Path | None:
    """Resolve *rel* under *raw_dir*, or ``None`` if it escapes.

    ``rel`` comes from the GitHub API's tree/compare response, so it is remote
    input. Two shapes would otherwise write outside the KB: a ``..`` segment,
    and — more quietly — an absolute path, because ``Path("/kb") / "/etc/x"``
    is ``/etc/x``, silently discarding the base. git rejects both in tree
    entries today, but a downloader must not depend on the remote to enforce
    where it writes.
    """
    candidate = (raw_dir / rel).resolve()
    root = raw_dir.resolve()
    if candidate != root and root not in candidate.parents:
        logger.warning("GitHub sync: refusing path outside the KB raw dir: %s", rel)
        return None
    return candidate


def _stored_dest(raw_dir: Path, rel: str, stored_names: dict[str, str]) -> Path | None:
    """The library's file of a source path; ``stored_names`` has those with another name there."""
    if rel in stored_names:
        dest = _contained_dest(raw_dir, stored_names[rel])
        if dest is not None and dest.exists():
            return dest
    return _contained_dest(raw_dir, rel)


def _filter_markdown_changes(changes, path_prefix, glob):
    from fnmatch import fnmatch

    prefix = path_prefix.strip("/")
    result = []
    for ch in changes:
        p = ch.path
        if prefix and not p.startswith(prefix + "/") and p != prefix:
            continue
        if not (_is_markdown(p) and (fnmatch(p, glob) or fnmatch(p.rsplit("/", 1)[-1], glob))):
            continue
        result.append(ch)
    return result


def _filter_markdown_entries(entries, path_prefix, glob):
    from fnmatch import fnmatch

    prefix = path_prefix.strip("/")
    result = []
    for e in entries:
        p = e.path
        if prefix and not p.startswith(prefix + "/") and p != prefix:
            continue
        if not (_is_markdown(p) and (fnmatch(p, glob) or fnmatch(p.rsplit("/", 1)[-1], glob))):
            continue
        result.append(e)
    return result


async def sync_source(kb_name, source, *, base_dir=DEFAULT_BASE_DIR, client=None):
    from deeptutor.services.rag.provider_binding import resolve_bound_provider

    accepted_indexing_snapshot = None
    if resolve_bound_provider(base_dir, kb_name) == "lightrag":
        from deeptutor.services.rag.pipelines.lightrag.indexing_policy import (
            bind_target,
            resolve_write_snapshot,
        )

        kb_dir = Path(base_dir) / kb_name
        try:
            accepted_indexing_snapshot = bind_target(
                await asyncio.to_thread(
                    resolve_write_snapshot, kb_dir, base_dir=str(base_dir), kb_name=kb_name
                ),
                kb_dir,
            )
        except Exception as exc:
            error = redact_sync_error(exc)
            _record_sync_failure(kb_name, source, base_dir, error)
            return SyncResult(ok=False, error=error)
    indexing_options = (
        {"accepted_indexing_snapshot": accepted_indexing_snapshot}
        if accepted_indexing_snapshot is not None
        else {}
    )
    client = client or GitHubClient(site_token=is_administrator_store(base_dir))
    kb_dir = Path(base_dir) / kb_name
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    repo = source["repo"]
    branch = source.get("branch") or "main"
    path_prefix = source.get("path") or ""
    glob = source.get("glob") or "*.md"
    old_sha = source.get("last_synced_sha") or ""
    known_names = source.get("stored_names") or {}
    stored_names = dict(known_names)

    try:
        latest_sha = await client.get_latest_commit_sha(repo, branch)
    except GitHubAPIError as exc:
        error = redact_sync_error(exc)
        _record_sync_failure(kb_name, source, base_dir, error)
        return SyncResult(ok=False, error=error)
    except Exception as exc:
        error = f"Failed to fetch latest SHA: {redact_sync_error(exc)}"
        _record_sync_failure(kb_name, source, base_dir, error)
        return SyncResult(ok=False, error=error)

    if old_sha and old_sha == latest_sha:
        _record_sync_success(kb_name, source, base_dir, sha=latest_sha)
        return SyncResult(ok=True, skipped=True)

    try:
        if not old_sha:
            result = await _full_sync(
                client,
                kb_name,
                raw_dir,
                repo,
                branch,
                path_prefix,
                glob,
                latest_sha,
                base_dir,
                added_by=source.get("added_by"),
                stored_names=stored_names,
                **indexing_options,
            )
        else:
            result = await _incremental_sync(
                client,
                kb_name,
                raw_dir,
                repo,
                branch,
                path_prefix,
                glob,
                old_sha,
                latest_sha,
                base_dir,
                added_by=source.get("added_by"),
                stored_names=stored_names,
                **indexing_options,
            )
    except GitHubAPIError as exc:
        error = redact_sync_error(exc)
        _record_sync_failure(kb_name, source, base_dir, error)
        return SyncResult(ok=False, error=error)
    except Exception as exc:
        error = redact_sync_error(exc)
        _record_sync_failure(kb_name, source, base_dir, error)
        return SyncResult(ok=False, error=error)
    finally:
        # After a failure, too: the next sync must find the files stored by this one.
        if stored_names != known_names:
            _record_stored_names(kb_name, source, base_dir, stored_names)

    if not result.ok:
        _record_sync_failure(kb_name, source, base_dir, result.error)
        return result

    _record_sync_success(
        kb_name,
        source,
        base_dir,
        sha=latest_sha,
        files_synced=result.files_added + result.files_updated,
    )
    return result


async def _full_sync(
    client,
    kb_name,
    raw_dir,
    repo,
    branch,
    path_prefix,
    glob,
    latest_sha,
    base_dir,
    *,
    added_by=None,
    stored_names=None,
    accepted_indexing_snapshot=None,
):
    tree = await client.get_tree(repo, branch, path_prefix=path_prefix, glob=glob)
    entries = _filter_markdown_entries(tree, path_prefix, glob)
    materials = SourceMaterials(raw_dir, base_dir, added_by)
    downloaded = await _download(
        client,
        repo,
        latest_sha,
        raw_dir,
        path_prefix,
        [entry.path for entry in entries],
        materials,
        stored_names,
    )
    if downloaded:
        await _index_files(
            kb_name,
            downloaded,
            base_dir,
            **(
                {"accepted_indexing_snapshot": accepted_indexing_snapshot}
                if accepted_indexing_snapshot is not None
                else {}
            ),
        )
    return SyncResult(ok=True, files_added=len(downloaded), files_kept=materials.kept)


async def _download(client, repo, sha, raw_dir, path_prefix, paths, materials, stored_names=None):
    """Fetch *paths* into raw/ and return the files that were written.

    One that wants the name of a deleted file gets another, which *stored_names* then has.
    """
    stored_names = {} if stored_names is None else stored_names
    raw_dir = raw_dir.resolve()
    deleted = deleted_files(raw_dir.parent)
    downloaded = []
    try:
        for path in paths:
            rel = _raw_rel_path(path, path_prefix)
            dest = _stored_dest(raw_dir, rel, stored_names)
            if dest is None:
                continue
            content = await client.download_file(repo, path, sha)
            # Asked after the download: another account may have added the name meanwhile.
            if not materials.may_change(dest):
                continue
            if not dest.exists():
                refused = refused_names(raw_dir, sha256(content).hexdigest(), deleted)
                dest = non_colliding(dest, refused)
                if (name := dest.relative_to(raw_dir).as_posix()) != rel:
                    stored_names[rel] = name
            materials.write(dest, content)
            downloaded.append(str(dest))
    finally:
        # A failed download must not leave the earlier files without their adder.
        materials.record()
    return downloaded


async def _incremental_sync(
    client,
    kb_name,
    raw_dir,
    repo,
    branch,
    path_prefix,
    glob,
    old_sha,
    new_sha,
    base_dir,
    *,
    added_by=None,
    stored_names=None,
    accepted_indexing_snapshot=None,
):
    all_changes = await client.compare_commits(repo, old_sha, new_sha)
    changes = _filter_markdown_changes(all_changes, path_prefix, glob)
    added_or_modified = []
    removed = []
    for ch in changes:
        rel = _raw_rel_path(ch.path, path_prefix)
        if ch.status == "removed":
            removed.append(rel)
        else:
            added_or_modified.append(ch.path)
    materials = SourceMaterials(raw_dir, base_dir, added_by)
    downloaded = await _download(
        client, repo, new_sha, raw_dir, path_prefix, added_or_modified, materials, stored_names
    )
    if downloaded:
        await _index_files(
            kb_name,
            downloaded,
            base_dir,
            **(
                {"accepted_indexing_snapshot": accepted_indexing_snapshot}
                if accepted_indexing_snapshot is not None
                else {}
            ),
        )
    removed_count = 0
    for rel in removed:
        target = _stored_dest(raw_dir, rel, stored_names or {})
        if target is not None and target.exists() and materials.may_change(target):
            try:
                from deeptutor.knowledge.add_documents import remove_raw_document
                from deeptutor.services.rag.book_catalog_builds import BookCatalogForget

                kb_dir = Path(base_dir) / kb_name
                key = target.relative_to(raw_dir.resolve()).as_posix()
                # Off the loop: it waits for the lock of the library.
                await asyncio.to_thread(remove_raw_document, kb_dir, target)
                # A removed book's persisted reader TOC goes with the file.
                await asyncio.to_thread(BookCatalogForget.forget, kb_name, base_dir, key)
                removed_count += 1
            except Exception as exc:
                logger.warning("Failed to remove %s: %s", rel, exc)
    return SyncResult(
        ok=True,
        files_added=len(downloaded),
        files_removed=removed_count,
        files_kept=materials.kept,
    )


async def _index_files(kb_name, file_paths, base_dir, *, accepted_indexing_snapshot=None):
    if not file_paths:
        return 0
    from deeptutor.knowledge.add_documents import add_documents

    count = await add_documents(
        kb_name=kb_name,
        source_files=file_paths,
        base_dir=base_dir,
        allow_duplicates=False,
        **(
            {"accepted_indexing_snapshot": accepted_indexing_snapshot}
            if accepted_indexing_snapshot is not None
            else {}
        ),
    )
    return count or 0
