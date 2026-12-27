# MIT-licensed project file (not derived from DeepTutor sources).
"""Comparing numbers, units and percentages with the stored answer."""

import pytest

from deeptutor.learning.grader import Grader
from tests.learning.grading_support import ScriptedJev, question


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer"),
    [
        ("5 km", "5000 m"),
        ("5km", "5000m"),
        ("1.5 m", "150 cm"),
        ("1,200 m", "1.2 km"),
        ("3.0e8", "3×10^8"),
        ("3.0e8", "3 x 10^8"),
        ("1.250 g", "1250 mg"),
        ("７２ km/h", "20 m/s"),
        ("１２３４ m", "1,234 m"),
        ("1 L", "1000 cm3"),
    ],
)
async def test_numeric_units_prefixes_and_scientific_notation(reference, answer):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == "correct", (reference, answer, outcome)
    assert outcome.ai_graded is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer"),
    [
        ("1 Pa", "1 N/m2"),
        ("1 W", "1 J/s"),
        ("1 kg/m3", "1 g/L"),
        ("1000 kg/m3", "1 g/mL"),
    ],
)
async def test_derived_units_are_compared_in_base_dimensions(reference, answer):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == "correct", (reference, answer, outcome)
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_derived_unit_conversion_detects_a_real_value_mismatch():
    outcome = await Grader().grade(question(route="numeric", expected="1 kg/m3"), "1 g/mL")
    assert outcome.result == "incorrect"
    assert outcome.ai_graded is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer"), [("5 m", "5 s"), ("5 kg", "5 m"), ("5 m/s", "5 m"), ("5 J", "5 W")]
)
async def test_the_right_number_with_another_quantity_is_wrong(reference, answer):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == "incorrect"
    assert outcome.counted is True
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_numeric_respects_reference_significant_figures():
    loose = await Grader().grade(question(route="numeric", expected="3.1"), "3.14")
    strict = await Grader().grade(question(route="numeric", expected="3.14"), "3.2")
    assert loose.result == "correct"
    assert strict.result == "incorrect"


@pytest.mark.asyncio
async def test_numeric_unparseable_falls_back_to_jev():
    client = ScriptedJev({"answers": {"fb1": {"score": 2}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected="x + y"), "y + x"
    )
    assert outcome.result == "correct"
    assert outcome.ai_graded is True
    # JEV did not report a confidence, so the default 0.5 keeps the verdict
    # out of mastery rather than pretending an unstated confidence is perfect.
    assert outcome.confidence == 0.5
    assert outcome.counted is False
    assert client.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer", "expected"),
    [
        ("1 L", "1000 mL", "correct"),
        ("1 L", "1 mL", "incorrect"),
        ("1 mL", "1 cm3", "correct"),
    ],
)
async def test_volume_units_use_cubic_metres(reference, answer, expected):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == expected
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_reference_unit_without_student_unit_is_lenient_but_noted():
    outcome = await Grader().grade(question(route="numeric", expected="5 km"), "5")
    assert outcome.result == "correct"
    assert outcome.ai_graded is False
    assert outcome.rationale[0]["note"] == "unit_missing"


@pytest.mark.asyncio
async def test_percent_reference_matches_the_unitless_ratio():
    outcome = await Grader().grade(question(route="numeric", expected="50%"), "0.5")
    assert outcome.result == "correct"
    assert outcome.counted is True
    raw = await Grader().grade(question(route="numeric", expected="50%"), "50")
    assert raw.result == "correct"
    assert raw.rationale[0]["note"] == "unit_missing"


@pytest.mark.asyncio
async def test_unitless_reference_matches_the_percent_ratio():
    outcome = await Grader().grade(question(route="numeric", expected="0.5"), "50%")
    assert outcome.result == "correct"
    assert outcome.ai_graded is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reference", "answer", "expected"),
    [
        ("50%", "50%", "correct"),
        ("50%", "5%", "incorrect"),
        ("0.5%", "0.5", "correct"),
        ("0.5%", "0.5 %", "correct"),
    ],
)
async def test_percent_units_are_compared_as_ratios(reference, answer, expected):
    outcome = await Grader().grade(question(route="numeric", expected=reference), answer)
    assert outcome.result == expected
    assert outcome.ai_graded is False


@pytest.mark.asyncio
async def test_zero_reference_uses_an_absolute_tolerance():
    near_zero = await Grader().grade(question(route="numeric", expected="0 m"), "1e-12")
    assert near_zero.result == "correct"
    assert near_zero.ai_graded is False

    not_zero = await Grader().grade(question(route="numeric", expected="0 m"), "1e-6")
    assert not_zero.result == "incorrect"
    assert not_zero.ai_graded is False


@pytest.mark.asyncio
async def test_student_adds_unit_when_reference_has_none_falls_back_to_jev():
    client = ScriptedJev({"answers": {"fb1": {"score": 2, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(question(route="numeric", expected="5"), "5 km")
    assert outcome.ai_graded is True
    assert outcome.result == "correct"
    assert client.calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("reference", "answer"), [("12", "1 2"), ("1 2", "12")])
async def test_normalize_numeric_does_not_merge_digits_across_whitespace(reference, answer):
    client = ScriptedJev({"answers": {"fb1": {"score": 1, "confidence": 0.95}}})
    outcome = await Grader(jev_client=client).grade(
        question(route="numeric", expected=reference), answer
    )
    assert outcome.ai_graded is True
    assert client.calls


def test_normalize_numeric_only_removes_boundary_and_thousands_spaces():
    grader = Grader()
    assert grader._normalize_numeric("1 2") == "1 2"
    assert grader._normalize_numeric("1 000 m") == "1000m"
    assert grader._normalize_numeric("1,234 m") == "1234m"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected", "reply", "decided"),
    [
        ("50", "50%", False),
        ("12", "12 %", False),
        ("0.5", "50%", True),
        ("50%", "0.5", True),
        ("50%", "50", True),
    ],
)
async def test_percent_answer_against_a_unitless_reference(expected, reply, decided):
    outcome = await Grader().grade(question(route="numeric", expected=expected), reply)
    assert outcome.counted is decided


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected", "reply", "result"),
    [
        ("100 cm", "1", None),
        ("5 km", "5000", None),
        ("5 km", "5", "correct"),
        ("20 mL", "0.02", "incorrect"),
        ("5 km", "7", "incorrect"),
    ],
)
async def test_missing_unit_counts_only_a_raw_match(expected, reply, result):
    outcome = await Grader().grade(question(route="numeric", expected=expected), reply)
    if result is None:
        assert outcome.counted is False
    else:
        assert outcome.counted is True
        assert outcome.result == result
