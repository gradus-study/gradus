"""Reject imports between the backend and the tutor service.

They are separate programs that meet only through the published contracts. Import-linter
cannot see this boundary, because the tutor packages are not importable from the root.
"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = {"deeptutor", "deeptutor_web"}
TUTOR = {"tutor", "plugin", "service", "tm", "tm_service", "teaching_pipe"}
# Directory of the importing code, and the packages it must not reach.
RULES = (("deeptutor", TUTOR), ("deeptutor_web", TUTOR), ("scripts", TUTOR), ("tutor", BACKEND))


def imported_packages(source: str) -> list[tuple[int, str]]:
    """Return line and top-level package of every absolute import, also by literal name."""
    found = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module or ""]
        elif isinstance(node, ast.Call) and node.args:
            called = getattr(node.func, "attr", getattr(node.func, "id", ""))
            target = node.args[0]
            if called in {"import_module", "__import__"} and isinstance(target, ast.Constant):
                names = [str(target.value)]
        found += [(node.lineno, name.split(".")[0]) for name in names]
    return found


def violations(root: Path) -> list[str]:
    """Return one actionable message for each import that crosses the boundary."""
    failures = []
    for directory, forbidden in RULES:
        for path in sorted((root / directory).rglob("*.py")):
            for line, package in imported_packages(path.read_text(encoding="utf-8")):
                if package in forbidden:
                    failures.append(
                        f"失败：{path.relative_to(root)}:{line} 导入了 {package}。"
                        "后端和讲解是两个程序，只能经 contracts/ 里的接口来往；请改为调用接口。"
                    )
    return failures


def main() -> int:
    """Check the whole checkout, because the rule has no accepted exceptions."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    failures = violations(parser.parse_args().repo)
    print("\n".join(failures) or "后端与讲解互不导入。")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
