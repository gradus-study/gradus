"""Contract for Gradus prompt packs: loud failures, lazy imports, no silent empty text."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from deeptutor.learning.prompts import LearningPrompts
from deeptutor.services.prompt.manager import PromptManager, PromptPackError
from deeptutor.services.rag.pipelines.library_search.prompt_pack import LibrarySearchPrompts


def test_module_pack_always_loads_english_regardless_of_language(tmp_path: Path) -> None:
    (tmp_path / "en.yaml").write_text("sample:\n  text: hello\n", encoding="utf-8")

    assert PromptManager.load_module_prompts(tmp_path, "zh") == {"sample": {"text": "hello"}}
    assert PromptManager.load_module_prompts(tmp_path, "ja") == {"sample": {"text": "hello"}}


def test_a_module_pack_missing_english_raises(tmp_path: Path) -> None:
    (tmp_path / "zh.yaml").write_text("sample: hello\n", encoding="utf-8")

    with pytest.raises(PromptPackError, match="No English prompt pack"):
        PromptManager.load_module_prompts(tmp_path, "zh")


def test_an_unparseable_module_pack_raises(tmp_path: Path) -> None:
    (tmp_path / "en.yaml").write_text("sample: [unclosed\n", encoding="utf-8")

    with pytest.raises(PromptPackError, match="Failed to load"):
        PromptManager.load_module_prompts(tmp_path, "zh")


def test_the_gradus_learning_pack_loads_single_en_pack_for_all_languages() -> None:
    en_pack = LearningPrompts.load("en")
    assert en_pack
    assert LearningPrompts.load("ja") == en_pack
    assert LearningPrompts.load("zh") == en_pack


def test_learning_pack_missing_section_and_key_are_errors() -> None:
    with pytest.raises(KeyError, match="no mapping|missing"):
        LearningPrompts.section("not_a_call")
    with pytest.raises(KeyError, match="semantic_assessment_judge.missing"):
        LearningPrompts.text(("semantic_assessment_judge", "missing"))


def test_library_search_missing_section_key_and_mapping_are_errors() -> None:
    with pytest.raises(KeyError, match="not_a_call"):
        LibrarySearchPrompts.section("not_a_call")
    with pytest.raises(KeyError, match="judge_type.missing"):
        LibrarySearchPrompts.text("judge_type", "missing")
    with pytest.raises(KeyError, match="judge_type.missing"):
        LibrarySearchPrompts.mapping("judge_type", "missing")


def test_judge_type_missing_a_protocol_label_raises(monkeypatch) -> None:
    from deeptutor.services.rag.pipelines.library_search.judge import TypeQuestionBuilder

    incomplete = {
        "judge_type": {
            "choice_question": "question",
            "descriptions": {"definition": "definition text"},
        }
    }
    monkeypatch.setattr(LibrarySearchPrompts, "pack", classmethod(lambda cls: incomplete))

    with pytest.raises(KeyError, match="judge_type.descriptions.theorem_statement"):
        TypeQuestionBuilder().build([1])


def test_gradus_modules_do_not_read_a_pack_while_importing() -> None:
    """A missing pack must fail the model call, not every import of the feature."""
    repo_root = Path(__file__).resolve().parents[2]
    script = textwrap.dedent(
        """
        from unittest.mock import patch

        import deeptutor.learning.prompts as learning_prompts
        from deeptutor.services.prompt.manager import PromptManager

        def _must_not_read(*args, **kwargs):
            raise AssertionError("prompt pack read at import time")

        with (
            patch.object(learning_prompts.LearningPrompts, "load", _must_not_read),
            patch.object(PromptManager, "load_module_prompts", _must_not_read),
        ):
            import deeptutor.learning.book_exercise
            import deeptutor.learning.course_binding
            import deeptutor.learning.course_draft
            import deeptutor.learning.course_matcher
            import deeptutor.learning.exercise_index
            import deeptutor.learning.fill_blank_jev
            import deeptutor.learning.outline_classifier
            import deeptutor.learning.semantic_assessment
            import deeptutor.services.jev.client
            import deeptutor.services.jev.prompt_pack
            import deeptutor.services.rag.pipelines.library_search.judge

        print("ok")
        """
    )
    env = os.environ.copy()
    pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(repo_root) + (os.pathsep + pythonpath if pythonpath else "")

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
