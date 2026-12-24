# Modified by the Gradus project, 2026.
"""Mastery Path prompts must not fall back to Chinese for every other language.

Only ``en.yaml`` and ``zh.yaml`` exist, and the old candidate list was
``[lang, "zh" if lang != "zh" else "en"]`` — so a Japanese learner got Chinese
prompt scaffolding while the rest of the book stayed Japanese (issue #712).
"""

from __future__ import annotations

import pytest

from deeptutor.learning.prompts import get_learning_prompts


@pytest.mark.parametrize("code", ["ja"])
def test_a_language_without_its_own_file_lands_on_english(code: str) -> None:
    assert get_learning_prompts(code) == get_learning_prompts("en")


def test_all_locales_load_the_english_prompt_pack() -> None:
    chinese = get_learning_prompts("zh")
    zh_tw = get_learning_prompts("zh-tw")
    english = get_learning_prompts("en")

    assert english
    assert chinese == english
    assert zh_tw == english
