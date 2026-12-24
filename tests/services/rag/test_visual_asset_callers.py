"""Every ``VisualAssetStore.read()`` caller passes a ``visual_blocks`` row.

``read(asset_id, row=...)`` skips the manifest index entirely.  A caller that
does not pass ``row`` falls back to the slim index, so a new no-row caller on a
per-image path silently reintroduces the cold-start cost.  This scan makes
that visible in CI: add the reason to ``NO_ROW_ALLOWLIST`` or pass ``row=``.
The row / no-row inventory itself lives in ``deeptutor/services/rag/README.md``.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PACKAGE = ROOT / "deeptutor"

#: ``(module, qualified call site) -> reason`` for reads without a row hint.
#: Empty on purpose: every in-tree read now either has a row or uses
#: ``resolve()``/``manifest_record()``, which return a typed status.
NO_ROW_ALLOWLIST: dict[tuple[str, str], str] = {}


class VisualAssetReadCallScanner(ast.NodeVisitor):
    """Find ``<store>.read(...)`` calls and whether they pass ``row=``."""

    STORE = "VisualAssetStore"

    def __init__(self, path: Path, module: str) -> None:
        self.path = path
        self.module = module
        self.findings: list[tuple[str, str, int, bool]] = []
        self._scopes: list[str] = []
        self._bound: list[set[str]] = [set()]
        self._class_attrs: list[set[str]] = []

    def _is_store_call(self, node: ast.AST) -> bool:
        return isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Name)
            and node.func.id == self.STORE
            or isinstance(node.func, ast.Attribute)
            and node.func.attr == self.STORE
        )

    def _binds_store(self, value: ast.AST | None) -> bool:
        return value is not None and self._is_store_call(value)

    def _qualified(self) -> str:
        return ".".join(self._scopes) or "<module>"

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scopes.append(node.name)
        self._bound.append(set())
        self.generic_visit(node)
        self._bound.pop()
        self._scopes.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.visit_FunctionDef(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scopes.append(node.name)
        self._class_attrs.append(set())
        self.generic_visit(node)
        self._class_attrs.pop()
        self._scopes.pop()

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._bind(target, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._bind(node.target, node.value)
        self.generic_visit(node)

    def _bind(self, target: ast.AST, value: ast.AST | None) -> None:
        if not self._binds_store(value):
            return
        if isinstance(target, ast.Name):
            self._bound[-1].add(target.id)
        elif (
            self._class_attrs
            and isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
        ):
            self._class_attrs[-1].add(f"{target.value.id}.{target.attr}")

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "read":
            if self._is_store_receiver(func.value):
                has_row = any(keyword.arg == "row" for keyword in node.keywords)
                self.findings.append((self.module, self._qualified(), node.lineno, has_row))
        self.generic_visit(node)

    def _is_store_receiver(self, value: ast.AST) -> bool:
        if isinstance(value, ast.Name) and any(value.id in frame for frame in self._bound):
            return True
        if self._binds_store(value):
            return True
        if (
            isinstance(value, ast.Attribute)
            and isinstance(value.value, ast.Name)
            and self._class_attrs
            and f"{value.value.id}.{value.attr}" in self._class_attrs[-1]
        ):
            return True
        return False


def _scan() -> list[tuple[str, str, int, bool]]:
    findings: list[tuple[str, str, int, bool]] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        module = path.relative_to(ROOT).with_suffix("").as_posix().replace("/", ".")
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        scanner = VisualAssetReadCallScanner(path, module)
        scanner.visit(tree)
        findings.extend(scanner.findings)
    return findings


def test_every_visual_asset_read_passes_a_row() -> None:
    findings = _scan()
    # One live call site is enough to prove the scan still matches the code;
    # the exact count changes with ordinary refactors and is not the contract.
    assert findings, f"the scan stopped finding VisualAssetStore.read callers: {findings}"
    offenders = [
        (module, scope, line)
        for module, scope, line, has_row in findings
        if not has_row and (module, scope) not in NO_ROW_ALLOWLIST
    ]
    assert not offenders, (
        "VisualAssetStore.read() without row= would fall back to the manifest index "
        f"(see deeptutor/services/rag/README.md): {offenders}"
    )


def test_allowlist_reasons_are_documented() -> None:
    for (module, scope), reason in NO_ROW_ALLOWLIST.items():
        assert reason.strip(), f"{module}:{scope} is allowlisted without a reason"
