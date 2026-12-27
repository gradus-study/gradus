"""Stop files that only forward to code that lives elsewhere.

When code moves, the old file is often left behind with nothing but imports that pass the new
names on. Such a file keeps the old path working, so callers never move. A Python file other
than __init__.py that holds only imports, a docstring and __all__, or a TypeScript file other than
index.ts and the route files Next.js loads by place that holds only `export ... from`, or imports
it exports again unchanged, fails when
this change adds it or turns an existing file into one. The ones already there are listed in
forwarding_modules.txt; an entry fails once its file is gone or does more than forward.
"""

from __future__ import annotations

import argparse
import ast
from pathlib import Path, PurePosixPath
import re
import sys

if __package__:
    from ._common import changed_files, default_base_ref, git, merge_base
else:
    from _common import changed_files, default_base_ref, git, merge_base

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_suffix(".txt")

PYTHON = (".py",)
SCRIPT = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
# Next.js loads these by their place under app/; re-exporting a page from there is how it is wired.
NEXT_ROUTE_FILES = {
    "page",
    "layout",
    "route",
    "template",
    "default",
    "loading",
    "error",
    "not-found",
    "global-error",
    "head",
}
RE_EXPORT = re.compile(
    r"""^\s*export\s+(?:type\s+)?(?:\*(?:\s+as\s+\w+)?|\{[^}]*\})\s+from\s+(['"])[^'"]+\1\s*$""",
    re.S,
)
# An import that binds names, and an export of names without `from` or of one name as default.
IMPORT = re.compile(
    r"""^\s*import\s+(?:type\s+)?(?:\w+\s*,?\s*)?(?:\*\s+as\s+\w+|\{[^}]*\})?\s+from\s+(['"])[^'"]+\1\s*$""",
    re.S,
)
EXPORT_NAMES = re.compile(
    r"^\s*export\s+(?:type\s+)?(?:\{[^}]*\}|default\s+[A-Za-z_$][\w$]*)\s*$", re.S
)
DIRECTIVE = re.compile(r"""^\s*(['"])use \w+\1\s*$""")
# A comment after code on the same line; lines with a quote after the // are left alone.
TRAILING_COMMENT = re.compile(r"""(?m)\s//[^'"\n]*$""")
HELP = (
    "这个文件只把别处的名字转发出去。改调用方，让它们直接引用新位置，然后删掉这个文件；"
    "不留旧路径（docs/rules/dead-code.md「不加转发层和兼容层」）。"
)


def exempt(path: str) -> bool:
    """Files whose job is to gather or re-export, and tests."""
    parts = PurePosixPath(path)
    if "tests" in parts.parts or parts.name.endswith((".d.ts", ".d.mts", ".d.cts")):
        return True
    if parts.name == "__init__.py" or (parts.stem == "index" and parts.suffix in SCRIPT):
        return True
    return path.startswith("web/app/") and parts.stem in NEXT_ROUTE_FILES


def python_forwards(source: str) -> bool:
    """Only imports, a leading docstring and __all__, with at least one import."""
    try:
        body = ast.parse(source).body
    except SyntaxError:
        return False
    imports = 0
    for index, node in enumerate(body):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            imports += not (isinstance(node, ast.ImportFrom) and node.module == "__future__")
        elif index == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not all(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                return False
            if not _names_only(node.value):
                return False
        else:
            return False
    return imports > 0


def _names_only(value: ast.expr | None) -> bool:
    """__all__ as a plain list or tuple of strings, so assigning it runs nothing."""
    return isinstance(value, (ast.List, ast.Tuple)) and all(
        isinstance(item, ast.Constant) and isinstance(item.value, str) for item in value.elts
    )


def script_forwards(source: str) -> bool:
    """Only re-exports and imports exported again, apart from comments and a "use client" line."""
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    source = re.sub(r"(?m)^\s*//.*$", "", source)
    source = TRAILING_COMMENT.sub("", source)
    statements = [s for s in re.split(r";|\n(?=\s*(?:export|import)\b)", source) if s.strip()]
    statements = [s for s in statements if not DIRECTIVE.match(s)]
    exports = [s for s in statements if RE_EXPORT.match(s) or EXPORT_NAMES.match(s)]
    imports = [s for s in statements if IMPORT.match(s)]
    return bool(exports) and len(exports) + len(imports) == len(statements)


def forwards(path: str, source: str) -> bool:
    if path.endswith(PYTHON):
        return python_forwards(source)
    if path.endswith(SCRIPT):
        return script_forwards(source)
    return False


def file_forwards(root: Path, path: str) -> bool:
    target = root / path
    if not path.endswith(PYTHON + SCRIPT) or exempt(path) or not target.is_file():
        return False
    return forwards(path, target.read_text(encoding="utf-8", errors="replace"))


def read_baseline(path: Path = BASELINE) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def check(root: Path, changed: dict[str, str], baseline: list[str]) -> list[str]:
    """Messages for new forwarding files and for baseline entries that no longer apply."""
    failures = []
    known = set(baseline)
    for path, status in sorted(changed.items()):
        if status != "D" and path not in known and file_forwards(root, path):
            failures.append(f"{path}：{HELP}")
    for path in baseline:
        if not (root / path).is_file():
            failures.append(f"forwarding_modules.txt 里的 {path} 已经不在了；删掉这一行。")
        elif not file_forwards(root, path):
            failures.append(f"forwarding_modules.txt 里的 {path} 已经不只是转发；删掉这一行。")
    return failures


def all_forwarding(root: Path) -> list[str]:
    """Every tracked forwarding file, for the weekly report."""
    tracked = git(root, "ls-files", "-z").split("\0")
    return [path for path in tracked if path and file_forwards(root, path)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", default=default_base_ref())
    parser.add_argument("--list-all", action="store_true", help="print every forwarding file")
    args = parser.parse_args(argv)
    if args.list_all:
        print("\n".join(all_forwarding(ROOT)))
        return 0
    try:
        base = merge_base(ROOT, args.base_ref)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    failures = check(ROOT, changed_files(ROOT, base), read_baseline())
    for message in failures:
        print(f"失败：{message}", file=sys.stderr)
    if failures:
        return 1
    print(f"没有新增的转发文件（merge-base {base[:12]}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
