"""Concept holdout shapes (A covered concept, B time rule, C seats).

Reuses the frozen gate fixtures (loaded by path, read only). Assertions use the concept_coverage trace
(second_round, rounds) and the judge request log, not only "judged after the first request": the whole-question
shortlist and the other concepts' round-one requests also come after the first request.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
GATES = ROOT / "tests" / "acceptance" / "cross_chapter_concepts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


C = _load("concept_gate_shapes", GATES / "test_cross_chapter_concepts_concept.py")
c1 = C.c1

QUESTION = "比较 本征 性质 和 线性 和 维数 的 关系"
CONCEPTS = {"特征值": ["本征 性质"], "线性": ["线性 核"], "维数": ["维数 空间"]}


def _docs() -> dict[str, list[Any]]:
    rows = [
        c1.doc("cha.md", None, f"本征 性质 特征值 第{i} 段 要点", page_index=i) for i in range(60)
    ]
    rows += [c1.doc("cha.md", None, f"线性 核 第{i} 段 说明", page_index=70 + i) for i in range(3)]
    rows += [
        c1.doc("cha.md", None, f"维数 空间 第{i} 段 说明", page_index=80 + i) for i in range(3)
    ]
    rows += [c1.doc("cha.md", None, "所谓 特征值 称为 矩阵 的 数 说明", page_index=90)]
    return {"cha.md": rows}


def _search(tmp_path: Path, t: float, others: float, on_call=None, search_timeout: float = 120.0):
    rig = C.build_rig(
        tmp_path,
        _docs(),
        question=QUESTION,
        config=C.make_config(search_timeout_seconds=search_timeout, **{C.config_knob_cover(): t}),
        concept_replies=[c1.concept_reply(CONCEPTS)],
        sub_scores={"特征值": 1.1, "线性": others, "维数": others},
        on_call=on_call,
    )
    result = C.run_search(rig, QUESTION, C.INTENT_CONCEPT)
    return rig, C.trace_of(result)["concept_coverage"]
