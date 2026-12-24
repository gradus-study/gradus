"""``FigureRetrievalRequest`` validation."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest
from pydantic import ValidationError

from deeptutor.adapters.tm_service.retrieval_service import FigureRetrievalRequest
from tests.acceptance.figure_images.helpers import figure_body


def _request(**overrides):
    return FigureRetrievalRequest(**figure_body("g" * 8, **overrides))


def test_defaults_are_include_images_false_and_max_side_1024() -> None:
    request = _request()
    assert request.include_images is False
    assert request.image_max_side == 1024


@pytest.mark.parametrize("side", [256, 1568, 1024])
def test_image_max_side_accepts_the_inclusive_range(side: int) -> None:
    assert _request(include_images=True, image_max_side=side).image_max_side == side


@pytest.mark.parametrize("side", [255, 1569, 0, -1])
def test_image_max_side_rejects_outside_the_range(side: int) -> None:
    with pytest.raises(ValidationError):
        _request(include_images=True, image_max_side=side)


def test_unknown_keys_are_still_forbidden() -> None:
    with pytest.raises(ValidationError):
        _request(bogus_field=1)


def test_include_images_rejects_a_non_boolean_word() -> None:
    with pytest.raises(ValidationError):
        _request(include_images="maybe")
