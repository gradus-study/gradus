"""Notes and outline sentences that are not in English are told from those that are, by their letters."""

import json
from pathlib import Path

import pytest

from tm.services import note_language
from tm.services.note_language import MOST_READ, is_english

RECORDED = json.loads((Path(__file__).parents[1] / "fixtures/teaching_plans/note-language.json").read_text("utf-8"))


@pytest.mark.parametrize("kind, english", [("english", True), ("other", False)])
def test_recorded_plans_are_told_apart(kind, english):
    assert [row for row in RECORDED[kind] if is_english(row["text"]) is not english] == []


@pytest.mark.parametrize("text", [
    "", "40–60 mL [1]", "相消", "$\\text{对任意的输入都有界的输出都是有界的}$ holds",
    "the student wrote “每个函数都连续，所以极限也连续” and stops there",
    'answers "为什么分母不能等于零呢，我不明白"',
    "一致收敛 (new: 对所有的点用同一个编号就够了, not one for each) → limit continuous",
    "slope (new: 直线上升的快慢（竖直除以水平）) = rise / run",
    "derive 柯西-黎曼方程", "《概率论与数理统计教程第三版》 [2] defines it by coverage",
    "$\\alpha,\\beta$: α + β = γ, λ > 0, Σ over k",
    "élève: « pente » = rise over run"])
def test_words_of_the_student_terms_and_formulas_do_not_count(text):
    assert is_english(text)


@pytest.mark.parametrize("text", [
    "先说明分母为零时式子没有意义，再约分", "分母がゼロになる場合を先に説明してから約分する",
    "분모가 영이 되는 경우를 먼저 설명한다", "Сначала объяснить, почему знаменатель не равен нулю",
    "先约去公因式 $1-z$，再看剩下的分母什么时候为零 [2]"])
def test_a_text_in_another_script_is_not_english(text):
    assert not is_english(text)


def test_only_the_beginning_of_a_long_text_is_read(monkeypatch):
    chinese = "先说明分母为零时式子没有意义，再约分。"
    assert is_english("abcd " * (MOST_READ // 5) + chinese * 1000)
    assert not is_english(chinese * 1000)
    read = []

    class Pattern:
        def sub(self, with_, text):
            read.append(len(text))
            return text

    monkeypatch.setattr(note_language, "_LEFT_OUT", Pattern())
    is_english("(new " * 100_000)
    is_english("a" * (MOST_READ - 1), "bcd", "e")
    assert read == [MOST_READ, MOST_READ - 1, 1, 0]


def test_an_unclosed_bracket_or_formula_is_read_quickly():
    for piece in ("(new ", "$$ ", "\\( ", "“", "[", "(new (a) "):
        assert is_english(piece * 5000)
