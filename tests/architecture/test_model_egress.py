"""Gradus production code reaches models through DeepTutor, except JevClient.

Every ``deeptutor/`` module is parsed. A module outside :data:`ALLOWED_SOURCES` may not
import an HTTP or model-SDK package and may not construct a client or send a request
through one; the allowlist registers the exemptions one path at a time, so a new
hand-written model call fails here instead of quietly shipping.

JEV is checked a second way: its endpoint string must appear in exactly one production
module, so a second JEV client cannot be added anywhere without failing.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path

FORBIDDEN_MODULES = ("httpx", "aiohttp", "requests", "openai", "urllib.request")
FORBIDDEN_CALL_NAMES = frozenset(
    {"AsyncOpenAI", "OpenAI", "AsyncClient", "Client", "ClientSession", "Session", "urlopen"}
)
FORBIDDEN_ATTRIBUTES = frozenset({"post", "get", "request", "put", "patch", "delete", "urlopen"})
HTTP_ROOTS = frozenset({"httpx", "aiohttp", "requests", "urllib"})
JEV_ENDPOINT = "/api/alpha/decisions"

#: Paths that may speak HTTP/model protocols, relative to ``deeptutor/``. A directory
#: entry ends with ``/``.
ALLOWED_SOURCES = (
    # DT's model layer — the one implementation this app calls.
    "services/llm/",
    # The single Gradus JEV transport.
    "services/jev/client.py",
    # Authorization and OIDC service clients are HTTP but never model calls.
    "access/casdoor_client.py",
    "access/provisioning.py",
    "multi_user/oidc.py",
    # Gradus transports the ticket puts out of scope: they speak non-model protocols.
    "services/rag/book_meta_lookup.py",  # Open Library / Crossref
    "adapters/tm_service/client.py",  # internal tm-service NDJSON stream
    "services/ocr_incremental/config.py",  # sets a timeout on the bibliography client
    "services/ocr_incremental/cloud_http.py",  # CA bundle for that same client
    "services/rag/library_search_client.py",  # internal library-search service HTTP, not model egress
    # DT-owned services and pipelines that are not part of the Gradus app surface.
    "plugins/",
    "services/mcp/",
    "services/subagent/",
    "services/embedding/",
    "services/voice/",
    "services/search/",
    "services/sandbox/",
    "services/parsing/",
    "services/github_source/",
    "services/codex_auth/",
    "services/config/context_window_detection.py",
    "services/config/readiness.py",
    "services/settings/provider_probe.py",
    "services/codebuddy_credentials.py",
    "services/github_copilot_auth.py",
    # DT's own retrieval connectors: remote services, never a model by URL.
    "services/rag/pipelines/ima/",
    "services/rag/pipelines/kiwix/",
    "services/rag/pipelines/lightrag_server/",
    "services/rag/pipelines/weknora/",
    "services/rag/hybrid/client.py",  # configured embedding/reranking service
    "runtime/agentic/",
    "tools/",
)


def _package_root() -> Path:
    return Path(__file__).resolve().parents[2] / "deeptutor"


def _covers(entry: str, relative: str) -> bool:
    return relative == entry or (entry.endswith("/") and relative.startswith(entry))


def _allowed(relative: str) -> bool:
    return any(_covers(entry, relative) for entry in ALLOWED_SOURCES)


def _production_files() -> list[Path]:
    return [
        path
        for path in sorted(_package_root().rglob("*.py"))
        if "__pycache__" not in path.parts and "tests" not in path.parts
    ]


def _rooted_name(node: ast.expr) -> str:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


def _violations(tree: ast.AST) -> list[str]:
    """Forbidden imports and client/request constructions, as readable lines."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in FORBIDDEN_MODULES or alias.name.startswith(
                    tuple(f"{module}." for module in FORBIDDEN_MODULES)
                ):
                    found.add(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level or not module:
                continue
            if module in FORBIDDEN_MODULES or module.startswith(
                tuple(f"{name}." for name in FORBIDDEN_MODULES)
            ):
                found.add(f"from {module} import ...")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if isinstance(function, ast.Name):
            if function.id in FORBIDDEN_CALL_NAMES:
                found.add(f"{function.id}(...)")
        elif isinstance(function, ast.Attribute):
            if _rooted_name(function) in HTTP_ROOTS and (
                function.attr in FORBIDDEN_ATTRIBUTES or function.attr in FORBIDDEN_CALL_NAMES
            ):
                found.add(f"{_rooted_name(function)}.{function.attr}(...)")
    return sorted(found)


@cache
def _violations_by_file() -> dict[str, list[str]]:
    root = _package_root()
    found: dict[str, list[str]] = {}
    for path in _production_files():
        found[path.relative_to(root).as_posix()] = _violations(
            ast.parse(path.read_text(encoding="utf-8"))
        )
    return found


def test_gradus_code_has_no_hand_written_model_call() -> None:
    violations = [
        f"{relative}: {violation}"
        for relative, found in _violations_by_file().items()
        if not _allowed(relative)
        for violation in found
    ]
    assert violations == [], "\n".join(violations)


def test_each_allowlist_entry_still_names_a_live_client() -> None:
    """A stale exemption would silently bless a hand-written client dropped at that path."""
    violating = _violations_by_file()
    stale = [
        entry
        for entry in ALLOWED_SOURCES
        if not any(_covers(entry, relative) for relative in violating)
    ]
    assert stale == [], f"Remove allowlist entries no longer needed: {stale}"


def test_jev_endpoint_is_named_only_by_its_one_client() -> None:
    root = _package_root()
    jev_client = root / "services" / "jev" / "client.py"
    named_by = [
        path.relative_to(root).as_posix()
        for path in _production_files()
        if path != jev_client and JEV_ENDPOINT in path.read_text(encoding="utf-8")
    ]
    assert jev_client.is_file()
    assert named_by == [], f"JEV is called outside {jev_client.name}: {named_by}"
