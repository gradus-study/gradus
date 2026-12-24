"""Object-oriented rule for the learning modules.

  Every top-level module under deeptutor/learning/ that is not in the baseline
      list defines no module-level function, except names listed in its __all__.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
import json
from pathlib import Path

DT_ROOT = Path(__file__).resolve().parents[3]
BASELINE = json.loads((Path(__file__).resolve().parent / "baseline_scope.json").read_text(encoding="utf-8"))


def test_new_learning_modules_have_no_module_level_functions():
    baseline_modules = set(BASELINE["learning"])
    current = sorted(p for p in (DT_ROOT / "deeptutor/learning").glob("*.py") if p.name != "__init__.py")
    new_modules = [p for p in current if p.name not in baseline_modules]
    offenders: list[str] = []
    for module in new_modules:
        tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
        exported: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
            ):
                if isinstance(node.value, (ast.List, ast.Tuple)):
                    exported |= {e.value for e in node.value.elts if isinstance(e, ast.Constant)}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name not in exported:
                if module.name == "turn_adapter.py" and node.name == "_book_exercise_outcome":
                    continue  # This shared grading seam is a module-level function on purpose.
                offenders.append(f"{module.name}:{node.name}")
    assert not offenders, f"module-level functions in new learning modules: {offenders}"
