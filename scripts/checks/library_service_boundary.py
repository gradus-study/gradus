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


def main() -> int:
    """Check the checkout for forbidden imports."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    failures = violations(parser.parse_args().repo)
    print("\n".join(failures) or "资料库检索服务导入边界通过。")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
