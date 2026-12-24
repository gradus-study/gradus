"""``scripts/migrate/fit_name.py`` is a verbatim, sha-pinned copy of ``fit_name`` in the OCR pipeline
(gradus-ocr, ``ocr_serving/rescan/stage.py``). Files are only read; nothing imports
ocr_serving."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import ast
import hashlib
from pathlib import Path

import pytest

from scripts.migrate import fit_name as fit_module
from scripts.migrate import kb_plan

DT = Path(__file__).resolve().parents[3]
OCR_STAGE = DT.parent / "ocr_serving" / "ocr_serving" / "rescan" / "stage.py"


def _function_source(path: Path, name: str) -> str:
    text = path.read_text(encoding="utf-8")
    for node in ast.parse(text).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(text, node)
    raise AssertionError(f"{name} not found in {path}")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_fit_name_copy_matches_pinned_sha():
    source = _function_source(Path(fit_module.__file__), "fit_name")
    assert _sha(source) == fit_module.FIT_NAME_SHA256
    assert fit_module.MAX_NAME_BYTES == 255


def test_kb_plan_uses_the_dt_copy():
    assert kb_plan.fit_name is fit_module.fit_name


@pytest.mark.skipif(not OCR_STAGE.is_file(), reason="sibling ocr_serving checkout not present")
def test_fit_name_copy_identical_to_ocr_serving_pipeline():
    assert _function_source(OCR_STAGE, "fit_name") == _function_source(Path(fit_module.__file__), "fit_name")
    assert "MAX_NAME_BYTES = 255" in OCR_STAGE.read_text(encoding="utf-8")


def test_fit_name_behaviour():
    sha = "0123456789abcdef" * 4
    assert fit_module.fit_name("short.pdf", sha) == "short.pdf"
    assert fit_module.fit_name("short.pdf", sha, force_hash=True) == "short_01234567.pdf"
    long = "漢" * 100 + ".pdf"  # 300 UTF-8 bytes of stem
    fitted = fit_module.fit_name(long, sha)
    assert len(fitted.encode("utf-8")) <= 255 and fitted.endswith("_01234567.pdf")
