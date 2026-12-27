"""Byte-for-byte guard for the Gradus prompt move.

Every fixture was generated from the code before the text moved into YAML.
The same call is rendered again here; any change to wording, indentation,
line order or trailing newline fails the test.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.prompt_golden_cases import all_cases

GOLDEN_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "prompt_golden"
CASE_NAMES = tuple(sorted(path.stem for path in GOLDEN_DIR.glob("*.txt")))


@pytest.fixture(scope="session")
def cases() -> dict[str, str]:
    """Render every call once, inside a test, never during collection."""
    rendered = all_cases()
    assert set(rendered) == set(CASE_NAMES)
    return rendered


def test_every_case_has_one_fixture_and_nothing_else(cases: dict[str, str]) -> None:
    assert set(cases) == set(CASE_NAMES)


@pytest.mark.parametrize("name", CASE_NAMES)
def test_prompt_is_byte_identical_to_the_golden(name: str, cases: dict[str, str]) -> None:
    expected = (GOLDEN_DIR / f"{name}.txt").read_bytes()
    assert cases[name].encode("utf-8") == expected


def test_multiline_yaml_blocks_keep_inner_newlines_and_no_trailing_newline() -> None:
    """Block scalars in the packs must not gain a trailing newline or lose indentation."""
    from deeptutor.learning.outline_classifier import OutlineClassifier

    user = OutlineClassifier.user_prompt("<node/>")
    assert user.endswith("</nodes>")
    assert "\n\n<nodes>\n<node/>\n</nodes>" in user


def test_render_fills_only_known_identifiers_and_keeps_json_braces() -> None:
    """``{name}`` placeholders are filled; protocol braces such as ``{"queries":...}`` stay literal."""
    from deeptutor.services.rag.pipelines.library_search.prompt_pack import LibrarySearchPrompts

    assert (
        LibrarySearchPrompts.render('{"queries": ["{value}"]}', value="x")
        == '{"queries": ["x"]}'
    )
    assert LibrarySearchPrompts.render("{unknown}", value="x") == "{unknown}"
