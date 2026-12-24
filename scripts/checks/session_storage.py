"""Find session-storage SQL and legacy call sites outside the session owner.

Function fingerprints restrict the exceptions to their reviewed operations.
This static guard complements imports; it is not a database authorization layer.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import cache
import hashlib
from pathlib import Path
import re

# WITH and UPDATE inside prose need SQL syntax; leading keywords may be fragments.
_SQL = re.compile(
    r"\b(?:SELECT|INSERT|DELETE|CREATE|ALTER|DROP|REPLACE|UPSERT)\b"
    r"|^\s*(?:UPDATE|WITH)\b"
    r"|\bUPDATE\b[\s\S]*?\bSET\b"
    r'|\bWITH\s+(?:RECURSIVE\s+)?["`\[]?\w+["`\]]?(?:\s*\([^)]*\))?\s+AS\s*\(',
    re.I,
)
_CREATE_TABLE = re.compile(
    r'\bCREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?(\w+)',
    re.I,
)
_ROOT = Path(__file__).resolve().parents[2]
# Include the schema initializers delegated to by SQLiteSessionStore.
_SCHEMA_PATHS = tuple(
    _ROOT / path
    for path in (
        "deeptutor/services/session/sqlite_store.py",
        "deeptutor/services/session/deletion_outbox.py",
        "deeptutor/services/practice/storage.py",
    )
)
_EXECUTE = {"execute", "executemany", "executescript"}
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPE = (*_FUNCTION, ast.ClassDef)
_LEGACY_MODULES = {
    "deeptutor.services.session",
    "deeptutor.services.session.source_inventory",
}


@dataclass(frozen=True)
class StorageSite:
    """A reviewed function body; line movement and comments do not change its key."""

    path: str
    function: str
    digest: str
    line: int

    @property
    def key(self) -> str:
        return f"{self.path}:{self.function}:{self.digest}"


def _literal_text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            " " if isinstance(part, ast.FormattedValue) else _literal_text(part)
            for part in node.values
        )
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _literal_text(node.left) + _literal_text(node.right)
    return ""


@cache
def _table_pattern(schemas: tuple[str, ...]) -> re.Pattern[str]:
    tables = {
        match.group(1)
        for source in schemas
        for node in ast.walk(ast.parse(source))
        for match in _CREATE_TABLE.finditer(_literal_text(node))
    }
    if not tables:
        raise ValueError("No session-owned CREATE TABLE definitions found")
    return re.compile(
        r"\b(?:" + "|".join(re.escape(name) for name in sorted(tables)) + r")\b", re.I
    )


def storage_sites(source: str, path: str) -> list[StorageSite]:
    """Locate raw SQL, physical session opens, and legacy session API references."""
    tree = ast.parse(source)
    table = _table_pattern(tuple(schema.read_text(encoding="utf-8") for schema in _SCHEMA_PATHS))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    aliases = {"_session_store"} if not path.startswith("deeptutor/services/workspace/") else set()
    sqlite_aliases = {"sqlite3", "sqlite3.dbapi2"}
    openers = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module in _LEGACY_MODULES and not path.startswith(
                "deeptutor/services/workspace/"
            ):
                aliases.update(alias.asname or alias.name for alias in node.names)
            if node.module in {"sqlite3", "sqlite3.dbapi2"}:
                openers.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name in {"connect", "Connection"}
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in {"sqlite3", "sqlite3.dbapi2"}:
                    sqlite_aliases.add(alias.asname or alias.name)
                if alias.name in _LEGACY_MODULES and not path.startswith(
                    "deeptutor/services/workspace/"
                ):
                    aliases.add(alias.asname or alias.name.split(".")[0])

    def scope(node: ast.AST) -> ast.AST:
        while node in parents:
            node = parents[node]
            if isinstance(node, _FUNCTION):
                return node
        return tree

    def qualified(node: ast.AST) -> str:
        names = []
        while node in parents:
            if isinstance(node, _SCOPE):
                names.append(node.name)
            node = parents[node]
        return ".".join(reversed(names)) or "<module>"

    def in_execute(node: ast.AST) -> bool:
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.Call):
                name = getattr(node.func, "attr", getattr(node.func, "id", None))
                if name in _EXECUTE:
                    return True
            if isinstance(node, _SCOPE):
                break
        return False

    flagged = set()
    for node in ast.walk(tree):
        owner = scope(node)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in aliases:
            flagged.add(owner)
        # Exclude docstrings, even if they describe session SQL.
        text = "" if isinstance(parents.get(node), ast.Expr) else _literal_text(node)
        if text and table.search(text) and (_SQL.search(text) or in_execute(node)):
            flagged.add(owner)
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        if name not in openers and name not in {
            f"{alias}.{method}" for alias in sqlite_aliases for method in ("connect", "Connection")
        }:
            continue
        body = ast.unparse(owner)
        if path == "deeptutor/services/workspace/data_migration.py":
            if not _owner_dispatch_dominates(node, parents):
                flagged.add(owner)
        elif (
            any(
                marker in body
                for marker in (
                    "chat_history.db",
                    "get_chat_history_db",
                    "_iter_chat_dbs",
                    "get_sqlite_session_store",
                )
            )
            or qualified(owner) == "PracticeStore.connect"
        ):
            flagged.add(owner)

    sites = []
    for node in flagged:
        # Pin the entire function, including helper calls, so a notebook exception
        # cannot quietly acquire a transcript operation on the same import edge.
        # AST JSON fields change between Python 3.12 and 3.15 (including
        # empty/default fields). Fingerprint the canonical source of the entire
        # owner instead, retaining SQL and helper calls but ignoring AST schema,
        # comments and line locations. Regenerate the reviewed baseline once.
        normalized = ast.unparse(node)
        sites.append(
            StorageSite(
                path,
                qualified(node),
                hashlib.sha256(normalized.encode()).hexdigest()[:16],
                getattr(node, "lineno", 1),
            )
        )
    return sorted(sites, key=lambda site: site.key)


def _owner_dispatch_dominates(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    """Require workspace generic openers to exclude the session DB first.

    The owner dispatch must return/continue, or put the generic opener in its
    else branch. Both source and destination are checked by restore; the
    snapshot destination derives from the source name before this dispatch.
    """
    call = node
    branches = []
    while node in parents:
        parent = parents[node]
        if isinstance(parent, ast.If) and node in parent.orelse:
            branches.append(parent)
        for field in ("body", "orelse"):
            statements = getattr(parent, field, [])
            if node not in statements:
                continue
            for previous in statements[: statements.index(node)]:
                if (
                    isinstance(previous, ast.If)
                    and previous.body
                    and isinstance(previous.body[-1], (ast.Return, ast.Continue, ast.Raise))
                ):
                    branches.append(previous)
        node = parent
    for branch in branches:
        condition = ast.unparse(branch.test)
        if condition not in {
            "path.name == 'chat_history.db'",
            "'chat_history.db' in {snapshot.name, destination.name}",
        }:
            continue
        # The guard must concern the actual opened path, not an unrelated variable.
        target = ast.unparse(call.args[0]) if call.args else ""
        if condition == "path.name == 'chat_history.db'":
            if target not in {
                "path",
                "destination",
                "f\"file:{quote(str(path), safe='/')}?mode=ro\"",
            }:
                continue
        elif target not in {"snapshot", "destination"}:
            continue
        if not any(
            isinstance(part, ast.Call)
            and ast.unparse(part.func)
            in {
                "session_workspace_operations().is_empty",
                "session_workspace_operations().backup",
                "session_workspace_operations().rebind_urls",
            }
            for statement in branch.body
            for part in ast.walk(statement)
        ):
            continue
        # A reassigned path after dispatch no longer carries its exclusion.
        if any(
            isinstance(part, ast.Name)
            and isinstance(part.ctx, (ast.Store, ast.Del))
            and part.id in {"path", "snapshot", "destination"}
            and branch.end_lineno < part.lineno < call.lineno
            for part in ast.walk(node)
        ):
            continue
        return True
    return False
