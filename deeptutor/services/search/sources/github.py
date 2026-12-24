"""GitHub source: selected files of a public repository at a pinned commit."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import hashlib
import json
import os
import re
from typing import Any
from urllib.parse import quote

from pydantic import SecretStr

from deeptutor.access.account import Unauthenticated, get_current_user
from deeptutor.services.research.primitives import choose_files, repository, source_path

from ..web_service import (
    GITHUB_COMMIT_MAX_BYTES,
    GITHUB_LIMITS,
    GITHUB_MAX_BYTES,
    GITHUB_TREE_MAX_BYTES,
    ErrorCode,
    FetchQuery,
    FileRead,
    Page,
    RuntimeCredentials,
    SourceSpec,
    WebServiceError,
)
from ._http import (
    ClientFactory,
    download,
    exception_error,
    fetch_budget,
    header_secret,
    is_plain_url,
    research_client,
    split_web_url,
    status_code_error,
)

SOURCE_ID = "github"
TOKEN = "github_token"
_API_HOST = "api.github.com"
HOSTS = frozenset({_API_HOST, "raw.githubusercontent.com"})
_PAGE_HOSTS = frozenset({"github.com", "www.github.com"})
_FILE_MAX_CHARS = 24_000
_PATH_MAX_CHARS = 300  # FileRead.path
_REVISION = re.compile(r"[A-Za-z0-9_./-]{1,100}")
# First path segments that GitHub serves itself, so /topics/python is no repository.
_SITE_PAGES = frozenset(
    "about apps collections customer-stories enterprise events explore features login "
    "marketplace notifications orgs readme resources search security settings solutions "
    "sponsors stars topics trending users".split()
)


def repository_at(url: str) -> tuple[str, str] | None:
    """Return (owner, name) when a URL is a repository's root page."""
    parsed = split_web_url(url)
    if parsed is None or parsed.hostname not in _PAGE_HOSTS:
        return None
    parts = parsed.path.strip("/").split("/")
    if len(parts) != 2 or parts[0].lower() in _SITE_PAGES:
        return None
    try:
        return repository(f"https://github.com/{parts[0]}/{parts[1]}")
    except ValueError:
        return None


def deployment_credentials() -> RuntimeCredentials | None:
    """Return the deployment token for an administrator's own request only."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        return None
    try:
        user = get_current_user()
    except Unauthenticated:
        return None
    return {TOKEN: SecretStr(token)} if user.is_admin else None


def _status_error(status: int, headers: Mapping[str, str]) -> ErrorCode:
    if status == 403:
        # GitHub signals primary and secondary limits as 403 with these headers.
        limited = headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
        return "rate_limited" if limited else "invalid_credentials"
    return status_code_error(status)


def _commit_error(status: int, headers: Mapping[str, str]) -> ErrorCode:
    # Asked for a named revision, the commits endpoint answers 422 when nothing matches.
    return "not_found" if status == 422 else _status_error(status, headers)


def _tree_error(status: int, headers: Mapping[str, str]) -> ErrorCode:
    # The commit was just read, so a missing listing says nothing about the repository.
    return "upstream_error" if status == 404 else _status_error(status, headers)


def _revision(value: str | None) -> str:
    revision = value or "HEAD"
    if not _REVISION.fullmatch(revision) or any(
        part.startswith(".") or ".." in part for part in revision.split("/")
    ):
        raise WebServiceError(SOURCE_ID, "bad_request")
    return revision


def _requested_paths(files: list[str]) -> list[str]:
    try:
        return [source_path(value) for value in files]
    except ValueError:
        raise WebServiceError(SOURCE_ID, "bad_request") from None


def _json_object(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise WebServiceError(SOURCE_ID, "upstream_error") from None
    if not isinstance(value, dict):
        raise WebServiceError(SOURCE_ID, "upstream_error")
    return value


class GithubSource:
    def __init__(self, client_factory: ClientFactory | None = None) -> None:
        self._client_factory = client_factory or research_client

    async def fetch(
        self, ref_or_url: str, opts: FetchQuery, creds: RuntimeCredentials | None
    ) -> Page:
        identity = repository_at(ref_or_url)
        if identity is None:
            raise WebServiceError(SOURCE_ID, "bad_request")
        owner, name = identity
        revision = _revision(opts.revision)
        requested = _requested_paths(opts.files)
        token = (creds or {}).get(TOKEN)
        host_headers = (
            {_API_HOST: {"Authorization": f"Bearer {header_secret(SOURCE_ID, token)}"}}
            if token
            else {}
        )

        loop = asyncio.get_running_loop()
        deadline = loop.time() + fetch_budget(opts)

        async def get(path: str, limit: int, accept="application/json", classify=_status_error):
            # One deadline for the whole fetch: once it passes, the files already
            # read are returned and the rest are marked without another request.
            if loop.time() >= deadline:
                raise WebServiceError(SOURCE_ID, "timeout")
            async with asyncio.timeout_at(deadline):
                return await download(
                    SOURCE_ID,
                    f"https://{_API_HOST}/repos/{owner}/{name}{path}",
                    client_factory=self._client_factory,
                    hosts=HOSTS,
                    limit=limit,
                    accept=accept,
                    host_headers=host_headers,
                    classify=classify,
                )

        commit = _json_object(
            await get(
                "/commits/" + quote(revision, safe=""),
                GITHUB_COMMIT_MAX_BYTES,
                classify=_commit_error if opts.revision else _status_error,
            )
        )
        sha = commit.get("sha")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise WebServiceError(SOURCE_ID, "upstream_error")
        tree = _json_object(
            await get(f"/git/trees/{sha}?recursive=1", GITHUB_TREE_MAX_BYTES, classify=_tree_error)
        )
        rows = tree.get("tree")
        if not isinstance(rows, list):
            raise WebServiceError(SOURCE_ID, "upstream_error")
        entries = {
            row["path"]: row.get("type") == "blob" and row.get("mode") != "120000"
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("path"), str)
        }
        tree_truncated = bool(tree.get("truncated"))
        readable = [path for path, is_file in entries.items() if is_file]

        async def read(path: str) -> FileRead:
            if path not in entries and tree_truncated:
                # GitHub cut the listing short, so absence proves nothing.
                return FileRead(path=path, status="unverified", error_code="upstream_error")
            if not entries.get(path):
                return FileRead(path=path, status="unavailable", error_code="not_found")
            try:
                data = await get(
                    f"/contents/{quote(path, safe='/')}?ref={sha}",
                    GITHUB_MAX_BYTES,
                    "application/vnd.github.raw+json",
                )
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                return FileRead(path=path, status="unverified", error_code="unreadable")
            except Exception as exc:
                return FileRead(path=path, status="unverified", error_code=exception_error(exc))
            return FileRead(
                path=path,
                status="read",
                text=text[:_FILE_MAX_CHARS],
                truncated=len(text) > _FILE_MAX_CHARS,
                sha256=hashlib.sha256(data).hexdigest(),
                url=f"https://github.com/{owner}/{name}/blob/{sha}/{quote(path, safe='/')}",
            )

        selected = requested or choose_files(
            [path for path in readable if len(path) <= _PATH_MAX_CHARS],
            any_readme=is_plain_url(opts),
        )
        repository_url = f"https://github.com/{owner}/{name}"
        return Page(
            source_id=SOURCE_ID,
            url=repository_url,
            title=repository_url,
            text="",
            content_type="text/plain",
            commit=sha,
            requested_ref=revision,
            tree_truncated=tree_truncated,
            files=[await read(path) for path in selected],
        )

    def spec(self) -> SourceSpec:
        return SourceSpec(
            id=SOURCE_ID,
            kinds=frozenset({"fetch"}),
            configured=lambda: True,
            limits=GITHUB_LIMITS,
            fetch=self.fetch,
            hosts=HOSTS,
        )
