"""Static and runtime checks for the staged academic persistence boundary."""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass
import hashlib
import inspect
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
DB = "deeptutor/learning/db.py"
REPOSITORIES = {
    "condition_similarity_jobs": "condition_similarity",
    "condition_pairs": "condition_pair",
    "turn_record_refs": "turn_record",
    **dict.fromkeys(
        (
            "learning_traits",
            "learning_trait_evidence",
            "learning_trait_evidence_turns",
            "learning_trait_removals",
            "learning_trait_removal_sessions",
        ),
        "trait",
    ),
    "mastery_schema_migrations": "db",
    "mastery_paths": "path",
    "mastery_off_course_paths": "path",
    "mastery_path_sessions": "path",
    "mastery_interactions": "path",
    "mastery_events": "path",
    "mastery_learning_evidence": "path",
    "mastery_path_leases": "path",
    "mastery_topic_meta": "path",
    "mastery_topic_sources": "path",
    "mastery_review_strategies": "path",
    **dict.fromkeys(
        (
            "tm_courses",
            "tm_course_aliases",
            "tm_session_courses",
            "tm_course_proposals",
            "tm_deleted_sessions",
            "tm_course_draft_choices",
            "tm_course_draft_jev",
            "tm_course_draft_versions",
        ),
        "course",
    ),
    **dict.fromkeys(
        (
            "tm_turn_records",
            "mastery_off_course_queue",
            "student_off_course_turns",
            "off_course_learning_records",
            "point_learning_records",
            "point_learning_navigation_facts",
            "point_learning_record_receipts",
            "tm_error_tags",
            "tm_events",
            "tm_attempt_meta",
            "tm_misconceptions",
            "tm_misconception_evidence",
            "tm_kp_facets",
            "tm_notation",
            "tm_answer_exposures",
            "_tm_rekey_refs",
        ),
        "teaching",
    ),
}
PURGE_SESSION_WRITERS = {
    "mastery_learning_evidence",
    "mastery_interactions",
    "mastery_events",
    "tm_misconception_evidence",
    "tm_misconceptions",
    "point_learning_records",
    "point_learning_navigation_facts",
}
GENERIC_OPENERS = {
    "deeptutor/services/workspace/data_migration.py": {
        "_empty_scaffold",
        "_snapshot",
        "_rebind_feature_urls",
        "_restore_database",
    },
}
DATABASE_USERS = {
    DB,
    "deeptutor/learning/application.py",
    "deeptutor/learning/storage.py",
    "deeptutor/learning/course_store.py",
    "deeptutor/learning/learning_data.py",
    "deeptutor/learning/condition_store.py",
    "deeptutor/learning/trait_store.py",
}
CONNECTION_METHODS = {
    "LearningDatabase": {
        "connect",
        "transaction",
        "maintenance_transaction",
        "store_connection",
    },
    "LearningApplication": {"_read", "_write", "_point_read"},
    "LearningStore": {"_connect"},
    "CourseStore": {"_read", "_write"},
    "LearningDataStore": {"_read", "_write"},
}
CONNECTION_OWNERS = {
    "LearningDatabase": DATABASE_USERS,
    "LearningApplication": {
        "deeptutor/learning/application.py",
        "deeptutor/learning/course_store.py",
        "deeptutor/learning/learning_data.py",
    },
    "LearningStore": DATABASE_USERS,
    "CourseStore": {"deeptutor/learning/course_store.py"},
    "LearningDataStore": {"deeptutor/learning/learning_data.py"},
}
DATABASE_FACTORIES = {"for_path"}
ALL_CONNECTION_METHODS = set().union(*CONNECTION_METHODS.values())
CONNECTION_FRAMES = {
    (path, f"{cls}.{method}")
    for cls, path in {
        "LearningDatabase": DB,
        "LearningApplication": "deeptutor/learning/application.py",
        "LearningStore": "deeptutor/learning/storage.py",
        "CourseStore": "deeptutor/learning/course_store.py",
        "LearningDataStore": "deeptutor/learning/learning_data.py",
    }.items()
    for method in CONNECTION_METHODS[cls]
}
SCOPES = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)


def _foreign_branch(node: ast.AST, parents: dict[ast.AST, ast.AST], target: ast.AST) -> bool:
    """Recognize a name-based academic dispatch that exits before a generic opener."""
    target_name = ast.unparse(target)
    if isinstance(target, ast.JoinedStr):
        fields = [part.value for part in target.values if isinstance(part, ast.FormattedValue)]
        if len(fields) == 1:
            value = fields[0]
            if isinstance(value, ast.Call) and value.args:
                value = value.args[0]
                if isinstance(value, ast.Call) and value.args:
                    value = value.args[0]
            target_name = ast.unparse(value)

    def dispatch(condition: ast.AST) -> bool:
        return (
            isinstance(condition, ast.Compare)
            and isinstance(condition.left, ast.Attribute)
            and condition.left.attr == "name"
            and ast.unparse(condition.left.value) == target_name
            and len(condition.ops) == 1
            and isinstance(condition.ops[0], ast.Eq)
            and isinstance(condition.comparators[0], ast.Constant)
            and condition.comparators[0].value == "mastery.sqlite3"
        )

    def reassigned(statements: list[ast.AST]) -> bool:
        return any(
            isinstance(part, (ast.Name, ast.Attribute))
            and isinstance(part.ctx, (ast.Store, ast.Del))
            and (
                ast.unparse(part) == target_name or ast.unparse(part).startswith(target_name + ".")
            )
            and part.lineno <= node.lineno
            for statement in statements
            for part in ast.walk(statement)
        )

    child = node
    intervening: list[ast.AST] = []
    while child in parents:
        parent = parents[child]
        if isinstance(parent, ast.If) and child in parent.orelse and dispatch(parent.test):
            return not reassigned(intervening + parent.orelse[: parent.orelse.index(child)])
        for field in ("body", "orelse"):
            statements = getattr(parent, field, [])
            if child not in statements:
                continue
            preceding = statements[: statements.index(child)]
            for index, previous in enumerate(preceding):
                if (
                    isinstance(previous, ast.If)
                    and dispatch(previous.test)
                    and previous.body
                    and isinstance(previous.body[-1], (ast.Return, ast.Continue, ast.Raise))
                ):
                    if not reassigned(intervening + previous.orelse + preceding[index + 1 :]):
                        return True
            intervening.extend(preceding)
        # Include assignments in enclosing expressions before the physical call.
        intervening.extend(
            part
            for part in ast.iter_child_nodes(parent)
            if part is not child and not isinstance(part, ast.stmt)
        )
        child = parent
    return False


class _Flow:
    def __init__(self, tree: ast.Module, parents: dict[ast.AST, ast.AST]) -> None:
        self.parents = parents
        self.bindings: dict[ast.AST, dict[str, list[tuple[ast.AST, ast.AST | str]]]] = {}
        for node in ast.walk(tree):
            scope = self.scope(node)
            entries = self.bindings.setdefault(scope, {})
            values = []
            if isinstance(node, ast.Assign):
                values = [(ast.unparse(target), node.value) for target in node.targets]
            elif isinstance(node, ast.AnnAssign):
                values = [(ast.unparse(node.target), node.value or node.annotation)]
            elif isinstance(node, ast.Import):
                values = [
                    (
                        alias.asname or alias.name.split(".")[0],
                        alias.name if alias.asname else alias.name.split(".")[0],
                    )
                    for alias in node.names
                ]
            elif isinstance(node, ast.ImportFrom):
                values = [
                    (alias.asname or alias.name, f"{node.module}.{alias.name}")
                    for alias in node.names
                ]
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                values = [(node.name, node)]
            elif isinstance(node, ast.arg) and node.annotation:
                values = [(node.arg, node.annotation)]
            for name, value in values:
                entries.setdefault(name, []).append((node, value))

    def scope(self, node: ast.AST) -> ast.AST:
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, SCOPES):
                return node
        return node

    def binding(self, node: ast.AST, name: str) -> ast.AST | str | None:
        scope = self.scope(node)
        while True:
            candidates = list(self.bindings.get(scope, {}).get(name, []))
            # Class attributes assigned in __init__ are visible to every method.
            if isinstance(scope, ast.ClassDef) and name.startswith("self."):
                for method in scope.body:
                    if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        candidates += self.bindings.get(method, {}).get(name, [])
            visible = [
                (site, value)
                for site, value in candidates
                if (site.end_lineno, site.end_col_offset) <= (node.lineno, node.col_offset)
                or scope is not self.scope(node)
            ]
            if visible:
                return max(visible, key=lambda item: (item[0].end_lineno, item[0].end_col_offset))[
                    1
                ]
            if isinstance(scope, ast.Module):
                return None
            scope = self.scope(scope)

    def values(
        self,
        node: ast.AST | str | None,
        seen: frozenset = frozenset(),
        arguments: dict[str, set[str]] | None = None,
    ) -> set[str]:
        if node is None or node in seen:
            return set()
        if isinstance(node, str):
            return {node}
        seen = seen | {node}
        arguments = arguments or {}
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else set()
        if isinstance(node, ast.Name):
            if node.id in arguments:
                return arguments[node.id]
            if node.id == "self":
                scope = self.scope(node)
                while not isinstance(scope, (ast.ClassDef, ast.Module)):
                    scope = self.scope(scope)
                return {getattr(scope, "name", "")}
            value = self.binding(node, node.id)
            return self.values(value, seen, arguments) if value is not None else {node.id}
        if isinstance(node, ast.Attribute):
            value = self.binding(node, ast.unparse(node))
            if value is not None:
                return self.values(value, seen, arguments)
            if node.attr.lower() in {"learning_store", "_learning_store", "mastery_store"}:
                return {"LearningStore"}
            base = self.values(node.value, seen, arguments)
            if node.attr in {"db_path", "default_db_path"} and self.academic_object(
                base | {ast.unparse(node.value)}
            ):
                return {"@academic-path"}
            if node.attr in {"_db", "_database"}:
                return {"LearningDatabase"}
            if node.attr == "_application":
                return {"LearningApplication"}
            return {f"{value}.{node.attr}" for value in base}
        if isinstance(node, ast.Call):
            functions = self.values(node.func, seen, arguments)
            if self.academic_object(functions):
                return functions
            if any(
                value.rsplit(".", 1)[-1] in DATABASE_FACTORIES
                and self.academic_object({value.rsplit(".", 1)[0]})
                for value in functions
            ):
                return {"LearningDatabase"}
            if "@academic-path" in functions:
                return {"@academic-path"}
            if isinstance(node.func, ast.Name):
                definition = self.binding(node.func, node.func.id)
            elif isinstance(node.func, ast.Attribute):
                scope = self.scope(node)
                while not isinstance(scope, (ast.ClassDef, ast.Module)):
                    scope = self.scope(scope)
                definition = next(
                    (
                        child
                        for child in getattr(scope, "body", [])
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and child.name == node.func.attr
                    ),
                    None,
                )
            else:
                definition = None
            if isinstance(definition, (ast.FunctionDef, ast.AsyncFunctionDef)):
                params = [arg.arg for arg in definition.args.args if arg.arg != "self"]
                passed = {
                    name: self.values(value, seen, arguments)
                    for name, value in zip(params, node.args, strict=False)
                }
                passed.update(
                    {
                        item.arg: self.values(item.value, seen, arguments)
                        for item in node.keywords
                        if item.arg
                    }
                )
                return set().union(
                    *(
                        self.values(child.value, seen | {definition}, passed)
                        for child in ast.walk(definition)
                        if isinstance(child, ast.Return) and self.scope(child) is definition
                    )
                )
            if isinstance(node.func, ast.Attribute) and node.func.attr in {
                "resolve",
                "absolute",
                "as_posix",
                "as_uri",
            }:
                return self.values(node.func.value, seen, arguments)
            if functions & {"str", "Path", "pathlib.Path", "urllib.parse.quote", "quote"}:
                return self.values(node.args[0], seen, arguments) if node.args else set()
            return set()
        if isinstance(node, ast.BinOp):
            left = self.values(node.left, seen, arguments)
            right = self.values(node.right, seen, arguments)
            if isinstance(node.op, ast.Add) and left and right:
                return {a + b for a in left for b in right}
            if isinstance(node.op, ast.Div):
                return {str(Path(a) / b) for a in left or {""} for b in right}
            return left | right
        if isinstance(node, ast.JoinedStr):
            result = {""}
            for part in node.values:
                suffixes = self.values(
                    part.value if isinstance(part, ast.FormattedValue) else part, seen, arguments
                )
                result = {prefix + suffix for prefix in result for suffix in suffixes or {""}}
            return result
        if isinstance(node, ast.IfExp):
            return self.values(node.body, seen, arguments) | self.values(
                node.orelse, seen, arguments
            )
        if isinstance(node, ast.BoolOp):
            return set().union(*(self.values(value, seen, arguments) for value in node.values))
        return set()

    @staticmethod
    def academic_object(values: set[str]) -> bool:
        return any(
            value.rsplit(".", 1)[-1].lower()
            in {
                "learningdatabase",
                "learningstore",
                "learning_store",
                "_learning_store",
                "mastery_store",
                "learningapplication",
                "coursestore",
                "learningdatastore",
            }
            for value in values
        )

    def academic_path(self, node: ast.AST | None) -> bool:
        return any(
            re.search(r"(?:^|[/\\:])(?:mastery\.sqlite3|@academic-path)(?:[?#]|$)", unquote(value))
            for value in self.values(node)
        )

    def local_connector(self, call: ast.Call) -> bool:
        func = call.func
        seen = set()
        while isinstance(func, ast.Name) and func not in seen:
            seen.add(func)
            func = self.binding(func, func.id)
        if not isinstance(func, ast.Attribute) or not isinstance(func.value, ast.Name):
            return False
        if func.value.id != "self":
            return False
        scope = self.scope(call)
        while not isinstance(scope, (ast.ClassDef, ast.Module)):
            scope = self.scope(scope)
        definition = next(
            (
                child
                for child in getattr(scope, "body", [])
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                and child.name == "_connect"
            ),
            None,
        )
        if definition is None or self.academic_object(self.values(func.value)):
            return False
        # Locally defined foreign connectors are not academic call sites. If their
        # constructor accepts an opaque path, the runtime factory guard checks it.
        return not any(
            self.academic_path(child.args[0])
            for child in ast.walk(definition)
            if isinstance(child, ast.Call) and child.args
        )


@dataclass(frozen=True)
class Violation:
    path: str
    function: str
    line: int
    rule: str
    statement: str

    @property
    def key(self) -> str:
        digest = hashlib.sha256(self.statement.encode()).hexdigest()[:16]
        return f"{self.path}:{self.function}:{self.rule}:{digest}"


def scan(source: str, path: str) -> list[Violation]:
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    flow = _Flow(tree, parents)
    repository = path.endswith("_repository.py")
    results: list[Violation] = []

    def report(node: ast.AST, rule: str) -> None:
        scope = node
        names = []
        while scope in parents:
            scope = parents[scope]
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.append(scope.name)
        # Dumps are diagnostics only; the stored exception list is empty.
        # Keep empty fields visible on 3.13+ for assertions inspecting statements.
        dump_options = {"show_empty": True} if sys.version_info >= (3, 13) else {}
        results.append(
            Violation(
                path, ".".join(reversed(names)), node.lineno, rule, ast.dump(node, **dump_options)
            )
        )

    def scope_name(node: ast.AST) -> str:
        scope = node
        names = []
        while scope in parents:
            scope = parents[scope]
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.append(scope.name)
        return ".".join(reversed(names))

    for node in ast.walk(tree):
        if repository and isinstance(node, ast.ImportFrom):
            if node.module in {"deeptutor.learning.db", "deeptutor.learning.storage"} or (
                node.module == "deeptutor.learning"
                and any(alias.name in {"db", "storage"} for alias in node.names)
            ):
                report(node, "repository-dependency")
        if (
            repository
            and isinstance(node, ast.Import)
            and any(
                alias.name in {"deeptutor.learning.db", "deeptutor.learning.storage"}
                for alias in node.names
            )
        ):
            report(node, "repository-dependency")
        if repository and isinstance(node, ast.arg):
            if node.arg in {"root", "db_path", "store", "learning_store", "database"}:
                report(node, "repository-path")
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else ""
        functions = flow.values(func)
        physical = bool(
            functions
            & {
                "sqlite3.connect",
                "sqlite3.Connection",
                "sqlite3.dbapi2.connect",
                "sqlite3.dbapi2.Connection",
                "aiosqlite.connect",
                "apsw.Connection",
            }
        )
        if path != DB and physical:
            scope = node
            while scope in parents and not isinstance(
                scope, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                scope = parents[scope]
            generic = getattr(scope, "name", "") in GENERIC_OPENERS.get(path, set())
            target = (
                node.args[0]
                if node.args
                else next(
                    (item.value for item in node.keywords if item.arg in {"database", "filename"}),
                    None,
                )
            )
            if flow.academic_path(target) or (
                generic and not _foreign_branch(node, parents, target)
            ):
                report(node, "physical-open")
        if (
            path != DB
            and (name == "_connect" or any(value.endswith("._connect") for value in functions))
            and not flow.local_connector(node)
        ):
            report(node, "store-open")
        access = False
        access_functions = functions.copy()
        if name in ALL_CONNECTION_METHODS and isinstance(func, ast.Attribute):
            receiver_values = flow.values(func.value)
            # Keep the source-text receiver unless flow resolved it to a known connection owner
            # type; placeholders such as an "Any" annotation must not hide "database".
            resolved = bool(receiver_values) and all(
                value.rsplit(".", 1)[-1] in CONNECTION_METHODS for value in receiver_values
            )
            if not resolved:
                access_functions.add(f"{ast.unparse(func.value)}.{name}")
        for value in access_functions:
            receiver, _, method = value.rpartition(".")
            kind = receiver.rsplit(".", 1)[-1]
            if method in CONNECTION_METHODS.get(kind, set()):
                access |= path not in CONNECTION_OWNERS[kind]
            elif method in ALL_CONNECTION_METHODS:
                if (
                    repository
                    or "database" in receiver.lower()
                    or receiver.endswith(("._db", "._database", "._application"))
                ):
                    access |= path not in DATABASE_USERS
        if (
            access
            and name != "_connect"
            and not any(value.endswith("._connect") for value in functions)
        ):
            report(node, "database-access")
        if repository and name in {"commit", "rollback", "close", "executescript"}:
            report(node, "repository-lifecycle")
        if name not in {"execute", "executemany", "executescript"} or not node.args:
            continue
        statements = flow.values(node.args[0])
        if repository and any(
            re.search(
                r"(?:^|;)\s*(SAVEPOINT|RELEASE|BEGIN|COMMIT|ROLLBACK|CREATE|ALTER|DROP)\b",
                sql,
                re.I,
            )
            for sql in statements
        ):
            report(node, "repository-lifecycle")
        if path == DB:
            continue
        for sql in sorted(statements):
            for table in re.findall(
                r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+(\w+)",
                sql,
                re.I,
            ):
                owner = REPOSITORIES.get(table)
                owner_file = "trait_store" if owner == "trait" else f"{owner}_repository"
                purge_writer = (
                    path == "deeptutor/learning/teaching_repository.py"
                    and scope_name(node) == "TeachingRepository.purge_session"
                    and table in PURGE_SESSION_WRITERS
                )
                if owner and not purge_writer and path != f"deeptutor/learning/{owner_file}.py":
                    report(node, f"writer:{table}")
    return results


def production_violations(root: Path = ROOT) -> list[Violation]:
    results = []
    for directory in ("deeptutor", "scripts", "apps"):
        for parent, directories, files in os.walk(root / directory):
            directories[:] = sorted(
                d for d in directories if d not in {"tests", "fixtures", "node_modules", ".venv"}
            )
            for filename in sorted(files):
                if filename.endswith(".py"):
                    path = Path(parent) / filename
                    results.extend(
                        scan(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix())
                    )
    return results


def additions(violations: list[Violation], allowlist: list[dict]) -> Counter:
    """Counts also reject a second copy of an otherwise grandfathered statement."""
    return Counter(v.key for v in violations) - Counter(entry["key"] for entry in allowlist)


def guarded_connect(original, academic_paths: set[Path], allowed: set[tuple[str, str, int]]):
    """Follow connection wrappers to the owning operation or first non-owner caller."""
    targets = {p.resolve() for p in academic_paths}

    def connect(database, *args, **kwargs):
        value = str(database)
        if kwargs.get("uri", len(args) > 6 and args[6]) and value.startswith("file:"):
            value = unquote(value.removeprefix("file:").split("?", 1)[0].split("#", 1)[0])
        if Path(value).resolve() in targets:
            frame = inspect.currentframe().f_back
            try:
                direct = True
                while frame is not None:
                    path = Path(frame.f_code.co_filename).resolve()
                    relative = (
                        path.relative_to(ROOT).as_posix()
                        if path.is_relative_to(ROOT)
                        else str(path)
                    )
                    caller = (relative, frame.f_code.co_qualname, frame.f_lineno)
                    if direct:
                        assert relative == DB or caller in allowed, (
                            f"academic physical open: {caller}"
                        )
                        direct = False
                    # contextmanager resumes generators in a stdlib frame.
                    if (
                        frame.f_globals.get("__name__") == "contextlib"
                        or (relative, frame.f_code.co_qualname) in CONNECTION_FRAMES
                    ):
                        frame = frame.f_back
                        continue
                    assert relative in DATABASE_USERS or caller in allowed, (
                        f"academic physical open: {caller}"
                    )
                    break
                else:
                    raise AssertionError("academic physical open: no owning operation")
            finally:
                del frame
        return original(database, *args, **kwargs)

    return connect
