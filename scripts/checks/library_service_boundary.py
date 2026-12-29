"""Check the import boundary around the independent library search service."""

from __future__ import annotations

import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULES = (
    (
        "library_search_service",
        {
            "deeptutor",
            "deeptutor_web",
            "tutor",
            "plugin",
            "service",
            "tm",
            "tm_service",
            "teaching_pipe",
        },
    ),
    ("deeptutor", {"library_search_service"}),
    ("deeptutor_web", {"library_search_service"}),
    ("tutor", {"library_search_service"}),
)
CONTRACT_EXPORTS = {
    "scripts/export_contracts.py",
    "library_search_service/export_contracts.py",
}
MIGRATION_SERVICE_IMPORTS = {
    "scripts/migrate/import_library_vectors.py",
}
TEST_SERVICE_ROOT = "tests/library_search_service/"
FULLTEXT_SQLITE_FILENAME = "fulltext_index.sqlite3"
FORBIDDEN_FULLTEXT_SYMBOLS = frozenset({"connect_database", "VisualBlockReader", "read_passages"})
FULLTEXT_SQLITE_EXEMPT = frozenset(
    {
        "deeptutor/services/rag/pipelines/library_search/fulltext_index/storage.py",
        "deeptutor/services/rag/hybrid/index.py",
        "scripts/migrate/import_library_vectors.py",
        "scripts/build_kb_dense_index.py",
    }
)
FULLTEXT_SQLITE_GUIDANCE = (
    "请改用 library_search_service 的 HTTP 接口（lib.read.v1 / lib.search.v2 / lib.status.v1），"
    "不要直接打开 fulltext_index SQLite。"
)
EVIDENCE_SESSION_GUIDANCE = (
    "证据代码不得直接导入 get_session_store 或 deeptutor.services.session；"
    "请改用资料库接口（attachment_libraries）或由调用方注入。"
)


def imported_packages(source: str) -> list[tuple[int, str]]:
    """Return imported names, including literal dynamic imports."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            module = node.module or ""
            names = (
                [f"{module}.{alias.name}" for alias in node.names]
                if module == "library_search_service"
                else [module]
            )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name | ast.Attribute)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            in {"import_module", "__import__"}
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            names = [str(node.args[0].value)]
        found.extend((node.lineno, name) for name in names)
    return found


def violations(root: Path) -> list[str]:
    """Return actionable import boundary failures in source and permitted callers."""
    failures: list[str] = []
    for directory, forbidden in RULES:
        for path in sorted((root / directory).rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            for line, imported in imported_packages(path.read_text(encoding="utf-8")):
                package = imported.split(".")[0]
                if package in forbidden:
                    failures.append(
                        f"失败：{relative}:{line} 导入了 {package}。"
                        "独立程序只能经 contracts/ 中的 lib.* HTTP 接口来往；请改用该接口。"
                    )
    for directory in ("scripts", "tests"):
        for path in sorted((root / directory).rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            service_test = relative.startswith(TEST_SERVICE_ROOT)
            for line, imported in imported_packages(path.read_text(encoding="utf-8")):
                package = imported.split(".")[0]
                allowed = (
                    service_test
                    or (
                        imported
                        in {
                            "library_search_service.contracts",
                            "library_search_service.export_contracts",
                        }
                        and (
                            relative in CONTRACT_EXPORTS or relative.startswith("tests/contracts/")
                        )
                    )
                    or (
                        relative in MIGRATION_SERVICE_IMPORTS
                        and imported.startswith("library_search_service.storage.")
                    )
                )
                if package == "library_search_service" and not allowed:
                    failures.append(
                        f"失败：{relative}:{line} 导入了 library_search_service。"
                        "脚本与后端测试只能导入契约；仅 scripts/migrate/import_library_vectors.py "
                        "可导入 storage/ 完成一次性迁移，服务行为测试放在 "
                        "tests/library_search_service/，其他调用请改用 lib.* HTTP 接口。"
                    )
    return failures


def _contains_fulltext_filename(node: ast.AST) -> bool:
    return any(
        isinstance(child, ast.Constant)
        and isinstance(child.value, str)
        and FULLTEXT_SQLITE_FILENAME in child.value
        for child in ast.walk(node)
    )


def _references_any_name(node: ast.AST, names: set[str]) -> bool:
    if not names:
        return False
    return any(isinstance(child, ast.Name) and child.id in names for child in ast.walk(node))


def fulltext_sqlite_violations(root: Path) -> list[str]:
    """Fail if deeptutor/ or scripts/ opens or imports fulltext_index SQLite directly."""
    failures: list[str] = []
    for directory in ("deeptutor", "scripts"):
        base = root / directory
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            if relative in FULLTEXT_SQLITE_EXEMPT:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            db_path_vars: set[str] = set()
            sqlite_aliases: set[str] = set()
            sqlite_connect_aliases: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "sqlite3":
                            sqlite_aliases.add(alias.asname or alias.name)
                elif (
                    isinstance(node, ast.ImportFrom) and not node.level and node.module == "sqlite3"
                ):
                    for alias in node.names:
                        if alias.name == "connect":
                            sqlite_connect_aliases.add(alias.asname or alias.name)
                elif isinstance(node, ast.Assign) and _contains_fulltext_filename(node.value):
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            db_path_vars.add(target.id)
                elif (
                    isinstance(node, ast.AnnAssign)
                    and node.value is not None
                    and isinstance(node.target, ast.Name)
                    and _contains_fulltext_filename(node.value)
                ):
                    db_path_vars.add(node.target.id)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and "fulltext_index" in (node.module or ""):
                    bad_names = sorted(
                        alias.name
                        for alias in node.names
                        if alias.name in FORBIDDEN_FULLTEXT_SYMBOLS
                    )
                    for name in bad_names:
                        failures.append(
                            f"失败：{relative}:{node.lineno} 从 {node.module} 导入了 {name}。"
                            f"{FULLTEXT_SQLITE_GUIDANCE}"
                        )
                elif isinstance(node, ast.Call):
                    callee = (
                        node.func.id
                        if isinstance(node.func, ast.Name)
                        else node.func.attr
                        if isinstance(node.func, ast.Attribute)
                        else ""
                    )
                    is_sqlite_connect = (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == "connect"
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in sqlite_aliases
                    ) or (
                        isinstance(node.func, ast.Name) and node.func.id in sqlite_connect_aliases
                    )
                    if callee in FORBIDDEN_FULLTEXT_SYMBOLS:
                        failures.append(
                            f"失败：{relative}:{node.lineno} 调用了 {callee}。"
                            f"{FULLTEXT_SQLITE_GUIDANCE}"
                        )
                    elif is_sqlite_connect and any(
                        _contains_fulltext_filename(arg) or _references_any_name(arg, db_path_vars)
                        for arg in (*node.args, *(kw.value for kw in node.keywords))
                    ):
                        failures.append(
                            f"失败：{relative}:{node.lineno} 通过 sqlite3.connect 直接打开 "
                            f"{FULLTEXT_SQLITE_FILENAME}。{FULLTEXT_SQLITE_GUIDANCE}"
                        )
    return failures


def _is_session_module(name: str) -> bool:
    return name == "deeptutor.services.session" or name.startswith("deeptutor.services.session.")


def _resolve_relative_module(relative_path: str, level: int, module: str | None) -> str:
    parts = relative_path.split("/")
    package_parts = parts[:-1]
    if level > len(package_parts):
        return module or ""
    base = package_parts[: len(package_parts) - level + 1]
    if module:
        return ".".join([*base, *module.split(".")])
    return ".".join(base)


# Exact (rel_path, target_module) legacy exemptions for tracked adapter files.
EVIDENCE_SESSION_LEGACY_ALLOWLIST = frozenset(
    {
        (
            "deeptutor/adapters/tm_service/source_attachment.py",
            "deeptutor.services.session.attachments",
        ),
        ("deeptutor/adapters/tm_service/source_attachment.py", "deeptutor.services.session.ports"),
        (
            "deeptutor/adapters/tm_service/retrieval_search_v5_runtime.py",
            "deeptutor.services.session.ports",
        ),
        ("deeptutor/adapters/tm_service/retrieval_service.py", "deeptutor.services.session.ports"),
    }
)


def _evidence_paths_from_contexts_yml(root: Path) -> list[Path]:
    """Parse ``contexts.证据.paths`` from ``contexts.yml`` without third-party YAML deps."""
    yml_path = root / "contexts.yml"
    if not yml_path.is_file():
        raise RuntimeError(f"Missing contexts manifest: {yml_path}")
    patterns: list[str] = []
    in_contexts = False
    in_evidence = False
    in_paths = False
    for raw in yml_path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            in_contexts = stripped == "contexts:"
            in_evidence = False
            in_paths = False
            continue
        if not in_contexts:
            continue
        if indent == 2:
            in_evidence = stripped in {"证据:", "evidence:"}
            in_paths = False
            continue
        if not in_evidence:
            continue
        if indent == 4:
            in_paths = stripped == "paths:"
            continue
        if in_paths and stripped.startswith("- "):
            entry = stripped[2:].split("#", 1)[0].strip().strip('"').strip("'")
            if entry:
                patterns.append(entry)
    if not patterns:
        raise RuntimeError(f"No evidence paths found in {yml_path}")
    paths: list[Path] = []
    for pattern in patterns:
        if not pattern.endswith((".py", "/**")):
            continue
        glob_pattern = f"{pattern}/*.py" if pattern.endswith("/**") else pattern
        for candidate in sorted(root.glob(glob_pattern)):
            if candidate.is_file() and candidate.suffix == ".py":
                paths.append(candidate)
    return paths


def evidence_session_violations(root: Path) -> list[str]:
    """Fail if evidence modules (from contexts.yml) import get_session_store or services.session."""
    failures: list[str] = []
    seen: set[Path] = set()
    paths: list[Path] = []
    for candidate in _evidence_paths_from_contexts_yml(root):
        if candidate not in seen:
            seen.add(candidate)
            paths.append(candidate)
    for path in paths:
        relative = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if (
                        _is_session_module(alias.name)
                        and (relative, alias.name) not in EVIDENCE_SESSION_LEGACY_ALLOWLIST
                    ):
                        failures.append(
                            f"失败：{relative}:{node.lineno} 导入了 {alias.name}。"
                            f"{EVIDENCE_SESSION_GUIDANCE}"
                        )
            elif isinstance(node, ast.ImportFrom):
                module = (
                    _resolve_relative_module(relative, node.level, node.module)
                    if node.level
                    else (node.module or "")
                )
                imported_session_alias = any(
                    _is_session_module(f"{module}.{alias.name}" if module else alias.name)
                    for alias in node.names
                )
                if (_is_session_module(module) or imported_session_alias) and (
                    relative,
                    module,
                ) not in EVIDENCE_SESSION_LEGACY_ALLOWLIST:
                    failures.append(
                        f"失败：{relative}:{node.lineno} 从 {module or '<relative>'} 导入。"
                        f"{EVIDENCE_SESSION_GUIDANCE}"
                    )
                elif any(alias.name == "get_session_store" for alias in node.names):
                    failures.append(
                        f"失败：{relative}:{node.lineno} 导入了 get_session_store。"
                        f"{EVIDENCE_SESSION_GUIDANCE}"
                    )
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name | ast.Attribute)
                and getattr(node.func, "id", getattr(node.func, "attr", ""))
                in {"import_module", "__import__"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and _is_session_module(str(node.args[0].value))
                and (relative, str(node.args[0].value)) not in EVIDENCE_SESSION_LEGACY_ALLOWLIST
            ):
                failures.append(
                    f"失败：{relative}:{node.lineno} 动态导入了 {node.args[0].value}。"
                    f"{EVIDENCE_SESSION_GUIDANCE}"
                )
    return failures


def main() -> int:
    """Check the checkout for forbidden imports and direct fulltext SQLite access."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    repo = parser.parse_args().repo
    failures = [
        *violations(repo),
        *fulltext_sqlite_violations(repo),
        *evidence_session_violations(repo),
    ]
    print("\n".join(failures) or "资料库检索服务导入边界通过。")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
