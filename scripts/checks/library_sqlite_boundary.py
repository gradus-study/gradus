"""Keep direct SQLite imports inside the library search storage package."""

from __future__ import annotations

import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def sqlite_import_lines(source: str) -> list[int]:
    """Return lines that import sqlite3 directly or through a literal dynamic import."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            alias.name == "sqlite3" or alias.name.startswith("sqlite3.") for alias in node.names
        ):
            lines.append(node.lineno)
        elif (
            isinstance(node, ast.ImportFrom)
            and not node.level
            and (node.module or "").split(".")[0] == "sqlite3"
        ):
            lines.append(node.lineno)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name | ast.Attribute)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            in {"import_module", "__import__"}
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and str(node.args[0].value).split(".")[0] == "sqlite3"
        ):
            lines.append(node.lineno)
    return lines


def violations(root: Path) -> list[str]:
    """Report SQLite imports and full-text writers outside the service."""
    failures: list[str] = []
    service = root / "library_search_service"
    for path in sorted(service.rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if relative.startswith("library_search_service/storage/"):
            continue
        for line in sqlite_import_lines(path.read_text(encoding="utf-8")):
            failures.append(
                f"失败：{relative}:{line} 直接导入 sqlite3；请改为经 storage/ 存储层操作。"
            )
    backend = root / "deeptutor"
    forbidden = (
        "create_database",
        "LocatorSchema.create",
        "storage.replace_document",
        "VisualIndexStore.replace_document",
        "storage.copy_document",
    )
    for path in sorted(backend.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root).as_posix()
        if relative == "deeptutor/services/rag/attachments.py":
            continue
        for line_number, source_line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), 1
        ):
            if any(token in source_line for token in forbidden):
                failures.append(
                    f"失败：{relative}:{line_number} 后端仍有全文索引写入；写入只能经资料库检索服务。"
                )
    return failures


def main() -> int:
    """Check the service's SQLite import ownership."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    failures = violations(parser.parse_args().repo)
    print("\n".join(failures) or "SQLite 只在 storage/ 层使用。")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
