"""Regression tests for image reference replacement safety."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import re
from types import SimpleNamespace

from deeptutor.services.jev.config import DEFAULT_JEV_MODEL
from deeptutor.services.rag.pipelines.library_search.figure_vision import (
    FigureVisionAsset,
    FigureVisionRequestBuilder,
)

REFERENCE_PATTERN = re.compile(r"\[\[figure-image-v\d+-\d{4,}\]\]")


def _candidates(count: int) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            asset_id=f"asset-{index:02d}",
            caption=f"图 2-{index} 的完整图注",
            page_context=f"第 {index} 张图的页面上下文",
            visual_kind="image",
            image_asset=FigureVisionAsset(
                image_format="png",
                data_base64="AA==",
                encoded_size=3,
            ),
        )
        for index in range(1, count + 1)
    ]


def test_twelve_references_are_fixed_width_unique_and_replaced_once() -> None:
    plan = FigureVisionRequestBuilder.build_plan(
        "解释这些插图",
        _candidates(12),
        mode="image_all",
        intent=None,
        model=DEFAULT_JEV_MODEL,
    )

    assert plan is not None
    assert len(plan.batches) == 1
    batch = plan.batches[0]
    references = list(batch.assets)
    assert len(references) == 12

    for left in references:
        for right in references:
            if left != right:
                assert left not in right

    assert all(batch.state.count(reference) == 1 for reference in references)
    assert REFERENCE_PATTERN.findall(batch.state) == references
    assert "@figure-image:" not in batch.state


def test_reference_namespace_avoids_candidate_text_collisions() -> None:
    candidates = _candidates(3)
    candidates[0].caption += " 原稿中写有 [[figure-image-v00-0001]]"
    plan = FigureVisionRequestBuilder.build_plan(
        "解释这些插图",
        candidates,
        mode="image_all",
        intent=None,
        model=DEFAULT_JEV_MODEL,
    )

    assert plan is not None
    batch = plan.batches[0]
    evidence = "\n".join(
        [
            candidate.caption + "\n" + candidate.page_context
            for candidate in candidates
        ]
    )
    assert all(reference not in evidence for reference in batch.assets)
    assert all(batch.state.count(reference) == 1 for reference in batch.assets)
