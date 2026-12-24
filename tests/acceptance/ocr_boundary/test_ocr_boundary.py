"""OCR boundary rules: the OCR pipeline lives in gradus-ocr (ocr_serving), not in this repo.

DeepTutor source must never import ``ocr_serving`` or a pipeline module that moved there, and the
converter stack (``scripts.rescan.vendors.mineru`` / ``paddle``) must import without the pipeline.
Offline only: reads source files or runs a subprocess that imports DeepTutor's own modules.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys

DT = Path(__file__).resolve().parents[3]

#: pipeline modules that live in ocr_serving (scripts/rescan minus the converters DT keeps)
PIPELINE = [
    "__main__.py", "backend.py", "cli.py", "coderestore.py", "glyphremap.py", "inproc_backend.py",
    "layerclass.py", "layerfix.py", "manifest.py", "mathfix.py", "planner.py", "reassemble.py", "render.py",
    "repair.py", "runner.py", "split.py", "stage.py", "structcheck.py", "structfix.py", "structfix_modal.py",
    "textlayer.py", "vllm_worker.py", "vendors/ovis.py",
]
PIPELINE_MODULE_NAMES = {p[:-3].replace("/", ".") for p in PIPELINE if p != "__main__.py"}


def _py_files(root: Path):
    for path in root.rglob("*.py"):
        if "__pycache__" not in path.parts:
            yield path


# ---------------------------------------------------------------- DT never imports ocr_serving


def test_dt_source_does_not_import_ocr_serving():
    # Text mentions and the subprocess call in ocr_incremental/engines.py are allowed; imports are not.
    hits = []
    for top in ("deeptutor", "scripts"):
        for path in _py_files(DT / top):
            if "acceptance" in path.parts:
                continue
            package = path.relative_to(DT).with_suffix("").parts[:-1]
            if any(t.split(".")[0] == "ocr_serving" for t in _import_targets(path, package)):
                hits.append(path.relative_to(DT).as_posix())
    assert not hits, f"DT source must not import ocr_serving: {hits}"


# ---------------------------------------------------------------- converter stack loads alone


def test_converter_stack_imports_without_pipeline_modules():
    code = (
        "import sys\n"
        "import scripts.rescan.vendors.mineru, scripts.rescan.vendors.paddle\n"
        "bad = [m for m in ('scripts.rescan.runner', 'scripts.rescan.textlayer', 'scripts.rescan.planner',"
        " 'scripts.rescan.vendors.ovis') if m in sys.modules]\n"
        "print('pipeline modules loaded:', bad)\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run([sys.executable, "-B", "-c", code], cwd=DT, env=env, capture_output=True,
                          text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr[-800:]


# ---------------------------------------------------------------- no DT code imports a moved module


def _import_targets(path: Path, package: tuple[str, ...]):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)] if node.level > 1 else package
                module = ".".join(base + ((node.module,) if node.module else ()))
            else:
                module = node.module or ""
            yield module
            for alias in node.names:
                yield f"{module}.{alias.name}" if module else alias.name


def test_no_dt_source_imports_a_moved_pipeline_module():
    # Scope: code that stays in DT. Pipeline files are skipped if a stale copy is still present.
    forbidden = {f"scripts.rescan.{name}" for name in PIPELINE_MODULE_NAMES}
    offenders = []
    for top in ("deeptutor", "scripts"):
        for path in _py_files(DT / top):
            if "acceptance" in path.parts or "tests" in path.parts:
                continue
            rel = path.relative_to(DT)
            if rel.parts[:2] == ("scripts", "rescan") and rel.relative_to(Path("scripts", "rescan")).as_posix() in set(PIPELINE):
                continue
            package = rel.with_suffix("").parts[:-1]
            for target in _import_targets(path, package):
                if target in forbidden or any(target.startswith(f + ".") for f in forbidden):
                    offenders.append(f"{path.relative_to(DT).as_posix()} -> {target}")
    assert not offenders, "DT code must not import moved pipeline modules: " + "; ".join(sorted(offenders))
