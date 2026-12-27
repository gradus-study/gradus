"""List the backend and tutor modules that the running programs never import.

Checks that look at one name at a time miss a group of modules that only import each other.
This one starts from the programs' entry points and the entry list (entrypoints.toml), follows
every import, and reports what it never reaches. Tests do not count: they are neither entry
points nor importers. A string that is nothing but a module name, or `module:attribute`, counts
as an import of it, and so does f"{__name__}.part": that is how routes in the module manifests
and lazy imports name their modules. A module named only in such a string, and used nowhere,
is therefore missed.
"""

from __future__ import annotations

import argparse
import ast
from collections.abc import Iterator
import json
from pathlib import Path, PurePosixPath
import re
import tomllib

if __package__:
    from .entrypoints import load_entries
else:
    from entrypoints import load_entries

ROOT = Path(__file__).resolve().parents[2]
# The directories each program puts on its import path. tutor/service/start.sh adds tutor/ and
# tutor/plugin/, so `tm.services.x` and `plugin.tm.services.x` are the same file.
IMPORT_ROOTS = ("", "tutor", "tutor/plugin")
ENTRY_FILES = (
    "deeptutor/api/main.py",
    "deeptutor/api/run_server.py",
    # tutor/service/start.sh runs `uvicorn service.tm_service.app:app`.
    "tutor/service/tm_service/app.py",
)
# A whole string that names a module, optionally with the attribute a loader takes from it.
REFERENCE = re.compile(r"(?P<module>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)(?::[A-Za-z_][\w.]*)?")


def is_test(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return "tests" in parts or path.startswith("tutor/gates/") or parts[-1] == "conftest.py"


def source_files(root: Path) -> list[str]:
    files = []
    for top in ("deeptutor", "tutor"):
        for path in (root / top).rglob("*.py"):
            relative = path.relative_to(root).as_posix()
            # tutor/scripts/ holds tools people run by hand, like scripts/; it is not part of the service.
            if (
                "__pycache__" in relative
                or is_test(relative)
                or relative.startswith("tutor/scripts/")
            ):
                continue
            files.append(relative)
    return sorted(files)


def module_names(path: str) -> list[str]:
    """Every dotted name the file is imported by, one per import root it sits under."""
    names = []
    for prefix in IMPORT_ROOTS:
        if prefix and not path.startswith(prefix + "/"):
            continue
        if not prefix and not path.startswith("deeptutor/"):
            continue
        parts = list(
            PurePosixPath(path[len(prefix) + 1 :] if prefix else path).with_suffix("").parts
        )
        if parts[-1] == "__init__":
            parts.pop()
        if parts:
            names.append(".".join(parts))
    return names


def _reference(text: str) -> str | None:
    match = REFERENCE.fullmatch(text.strip())
    return match["module"] if match else None


def _imports(tree: ast.AST, package: str, own: str) -> Iterator[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - node.level + 1]
                stem = ".".join(base + ([node.module] if node.module else []))
            else:
                stem = node.module or ""
            yield stem
            for alias in node.names:
                yield f"{stem}.{alias.name}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if reference := _reference(node.value):
                yield reference
        elif isinstance(node, ast.JoinedStr) and len(node.values) == 2:
            head, tail = node.values
            # f"{__name__}.loader" in a lazy import.
            if (
                isinstance(head, ast.FormattedValue)
                and isinstance(head.value, ast.Name)
                and head.value.id == "__name__"
                and isinstance(tail, ast.Constant)
                and isinstance(tail.value, str)
                and (reference := _reference(own + tail.value))
            ):
                yield reference


def _with_parents(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:end]) for end in range(1, len(parts) + 1)]


def build_graph(root: Path, files: list[str]) -> tuple[dict[str, set[str]], dict[str, str]]:
    """Edges from each file to the files it imports, and the file behind every module name."""
    by_name: dict[str, str] = {}
    for path in files:
        for name in module_names(path):
            by_name.setdefault(name, path)
    graph: dict[str, set[str]] = {}
    for path in files:
        names = module_names(path)
        package = names[0] if path.endswith("__init__.py") else names[0].rpartition(".")[0]
        targets: set[str] = set()
        # Importing a module runs the __init__ of every package above it.
        for parent in _with_parents(names[0])[:-1]:
            if parent in by_name:
                targets.add(by_name[parent])
        try:
            tree = ast.parse((root / path).read_text(encoding="utf-8"))
        except SyntaxError:
            graph[path] = targets
            continue
        for name in _imports(tree, package, names[0]):
            for candidate in _with_parents(name):
                if candidate in by_name:
                    targets.add(by_name[candidate])
        graph[path] = targets - {path}
    return graph, by_name


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def entry_points(root: Path, by_name: dict[str, str], listed: list[str]) -> set[str]:
    """The programs, module manifests, packaging entry points and the entry list."""
    found = {path for path in ENTRY_FILES if (root / path).is_file()}
    found |= {path for path in by_name.values() if path.endswith("__main__.py")}
    references = []
    for manifest in sorted((root / "deeptutor/modules/manifests").glob("*.json")):
        references += _strings(json.loads(manifest.read_text(encoding="utf-8")))
    if (root / "pyproject.toml").is_file():
        settings = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        references += _strings(settings.get("project", {}).get("entry-points", {}))
    for text in references:
        if module := _reference(text):
            for candidate in _with_parents(module):
                if candidate in by_name:
                    found.add(by_name[candidate])
    found |= {path for path in listed if path.endswith(".py") and (root / path).is_file()}
    return found


def unreachable(root: Path = ROOT, listed: list[str] | None = None) -> list[str]:
    if listed is None:
        listed = [entry.path for entry in load_entries()]
    files = source_files(root)
    graph, by_name = build_graph(root, files)
    seen: set[str] = set()
    stack = sorted(entry_points(root, by_name, listed))
    while stack:
        path = stack.pop()
        if path not in seen:
            seen.add(path)
            stack.extend(graph.get(path, ()))
    return [path for path in files if path not in seen and not path.endswith("__init__.py")]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    print("\n".join(unreachable()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
