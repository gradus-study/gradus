"""The book-exercise picker poses from the cached exercise index with one JEV call.

Synthetic fixtures only (an in-memory index, a fake JEV); no network, no real learning data, no book text.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import random
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.learning import book_exercise
from deeptutor.learning.book_exercise import (
    AnswerShape,
    BookExerciseConfig,
    BookExercisePicker,
    BookExerciseUnavailable,
    ChapterOption,
    ExerciseCandidate,
    GradingRoutes,
    QuestionBankExerciseIndex,
    QuestionBankExerciseSources,
)
from deeptutor.learning.semantic_assessment import exact_with_reason
from tests.learning.exercise_fakes import (
    ChoiceJev,
    FakeExerciseHistory,
    FakeFingerprints,
    FakeIndex,
    FakeSources,
    problem,
    single_exercise_picker,
    source,
)

CHOICE_EXERCISE = "1. SYNTH-EX-CHOICE 选择正确的选项\nA. 甲\nB. 乙\nC. 丙"


@dataclass
class FakeRef:
    document_key: str


@dataclass
class FakePolicy:
    allow_exam_questions: bool = False


@dataclass
class FakePoint:
    id: str = "kp1"
    name: str = "二次函数的定义"


@dataclass
class FakeRequest:
    requirements: str = "SYNTH requirements"
    source_refs: list[Any] = field(default_factory=list)
    question_type: str = ""
    practice_only: bool = False
    source_policy: FakePolicy = field(default_factory=FakePolicy)


def _pose(
    picker: BookExercisePicker, request: FakeRequest | None = None, *, target: int | None = None
):
    if target is not None:
        picker._target_level_for = lambda _kp: target
    return asyncio.run(
        picker.pose(
            request=request or FakeRequest(),
            knowledge_point=FakePoint(),
            goal="SYNTH goal",
            chapter="第1章",
        )
    )


def _reason(picker: BookExercisePicker, request: FakeRequest | None = None) -> str:
    with pytest.raises(BookExerciseUnavailable) as caught:
        _pose(picker, request)
    return caught.value.reason


def _world(chapters, problems, *, jev: ChoiceJev | None = None, **picker_kwargs):
    src = source()
    index = FakeIndex().add(src, chapters, problems)
    jev = jev or ChoiceJev()
    picker = BookExercisePicker(
        jev=jev,
        knowledge_bases=("kb-a",),
        exercise_sources=FakeSources([src]),
        index=index,
        rng=random.Random(0),
        **picker_kwargs,
    )
    return picker, jev, index


@pytest.mark.parametrize(
    ("environment_model", "explicit_model", "expected"),
    [
        (None, None, "typesafe/jev-1.16"),
        ("custom/environment", None, "custom/environment"),
        ("custom/environment", "custom/explicit", "custom/explicit"),
    ],
)
def test_picker_uses_shared_model_with_environment_and_explicit_overrides(
    monkeypatch, environment_model, explicit_model, expected
):
    from deeptutor.services.jev.config import DEFAULT_JEV_MODEL

    monkeypatch.delenv("DEEPTUTOR_JEV_MODEL", raising=False)
    if environment_model is not None:
        monkeypatch.setenv("DEEPTUTOR_JEV_MODEL", environment_model)
    picker, jev, _ = _world(
        [("1", "第1章 SYNTH", "ok")],
        {"1": [problem("1", "1. SYNTH 求 3+4 的值。", answer="7")]},
        model=explicit_model,
    )
    asyncio.run(
        picker._choose_chapter(
            [ChapterOption(source=source(), chapter_key="1", title="SYNTH", status="ok")],
            name="SYNTH",
            goal="SYNTH goal",
            chapter="第1章",
        )
    )
    assert jev.bodies[0]["model"] == expected
    if environment_model is None:
        assert expected == DEFAULT_JEV_MODEL


class TestOneJevCall:
    def test_pose_makes_exactly_one_jev_call_and_reads_one_chapter(self):
        picker, jev, index = _world(
            [("1", "第1章 SYNTH", "ok"), ("2", "第2章 SYNTH", "ok")],
            {
                "1": [problem("1", "1. SYNTH-EX-ONE 求 3+4 的值。", answer="7")],
                "2": [problem("1", "1. SYNTH-OTHER")],
            },
        )
        pending = _pose(picker)
        assert len(jev.bodies) == 1
        question = jev.bodies[0]["questions"]["chapter1"]
        assert question["type"] == "choice"
        assert set(question["criteria"]) == {"c1", "c2", "none"}
        assert index.problem_reads == [("src-kb-a", "1")]
        assert "SYNTH-EX-ONE" in pending.prompt
        assert pending.expected_answer == "7"

    def test_the_chosen_option_decides_the_chapter(self):
        picker, _jev, index = _world(
            [("1", "第1章", "ok"), ("2", "第2章", "ok")],
            {"1": [problem("1", "1. SYNTH-ONE")], "2": [problem("1", "1. SYNTH-TWO")]},
            jev=ChoiceJev("c2"),
        )
        assert "SYNTH-TWO" in _pose(picker).prompt
        assert index.problem_reads == [("src-kb-a", "2")]

    def test_several_sources_label_their_options_by_book(self):
        first, second = (
            source(),
            source(source_id="src-b", document_key="doc-b", name="SYNTH 第二本"),
        )
        index = FakeIndex().add(first, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH-A")]})
        index.add(second, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH-B")]})
        jev = ChoiceJev("c2")
        picker = BookExercisePicker(
            jev=jev,
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([first, second]),
            index=index,
        )
        assert "SYNTH-B" in _pose(picker).prompt
        labels = jev.bodies[0]["questions"]["chapter1"]["criteria"]
        assert labels["c2"].startswith("SYNTH 第二本")


class TestNotConfigured:
    def test_a_needs_review_chapter_is_never_posed(self):
        picker, jev, index = _world(
            [("1", "第1章", "needs_review")], {"1": [problem("1", "1. SYNTH")]}
        )
        assert _reason(picker) == BookExercisePicker.CHAPTER_NEEDS_REVIEW
        assert BookExercisePicker.CHAPTER_NEEDS_REVIEW in BookExercisePicker.NOT_CONFIGURED
        assert index.problem_reads == []
        assert len(jev.bodies) == 1

    def test_a_chapter_without_exercises_is_not_configured(self):
        picker, _jev, _index = _world([("1", "第1章", "no_exercises")], {})
        assert _reason(picker) == BookExercisePicker.CHAPTER_NO_EXERCISES

    def test_none_of_the_chapters_is_not_configured(self):
        picker, _jev, _index = _world(
            [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH")]}, jev=ChoiceJev("none")
        )
        assert _reason(picker) == BookExercisePicker.CHAPTER_NOT_FOUND

    def test_no_source_is_not_configured(self):
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([]),
            index=FakeIndex(),
        )
        assert _reason(picker) == BookExercisePicker.NO_SOURCES

    def test_a_building_or_failed_index_is_not_configured_and_makes_no_jev_call(self):
        for status in ("building", "failed"):
            src = source()
            jev = ChoiceJev()
            index = FakeIndex().add(
                src, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH")]}, status=status
            )
            picker = BookExercisePicker(
                jev=jev, knowledge_bases=("kb-a",), exercise_sources=FakeSources([src]), index=index
            )
            assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY
            assert jev.bodies == []

    def test_a_jev_failure_is_transient_not_not_configured(self):
        class Broken:
            async def __call__(self, body):
                raise RuntimeError("down")

        picker, _jev, _index = _world([("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH")]})
        picker._jev = Broken()
        reason = _reason(picker)
        assert reason == "judge_unavailable" and reason not in BookExercisePicker.NOT_CONFIGURED

    def test_there_is_no_full_text_search_fallback(self):
        """The picker has no searcher at all: only the cache and the one choice call."""
        picker, _jev, _index = _world([("1", "第1章", "no_exercises")], {})
        assert not hasattr(picker, "_searcher")
        assert _reason(picker) == BookExercisePicker.CHAPTER_NO_EXERCISES


class TestStaleIndex:
    def test_a_changed_source_configuration_is_stale_and_rebuilt(self):
        src = source()
        index = FakeIndex().add(
            src, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH")]}, config_hash="old"
        )
        stale: list[str] = []
        jev = ChoiceJev()
        picker = BookExercisePicker(
            jev=jev,
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([src]),
            index=index,
            on_stale=stale.append,
        )
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY
        assert stale == ["src-kb-a"] and jev.bodies == []

    def test_a_re_ocr_of_the_book_or_the_answer_book_is_stale(self):
        for changed in (("kb-a", "doc-book"), ("kb-a", "doc-solutions")):
            stale: list[str] = []
            picker, _jev, _index = _world(
                [("1", "第1章", "ok")],
                {"1": [problem("1", "1. SYNTH")]},
                fingerprints=FakeFingerprints({changed: "fp-new"}),
                on_stale=stale.append,
            )
            assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY
            assert stale == ["src-kb-a"]

    def test_matching_fingerprints_pose_normally(self):
        picker, _jev, _index = _world(
            [("1", "第1章", "ok")],
            {"1": [problem("1", "1. SYNTH-OK")]},
            fingerprints=FakeFingerprints(),
        )
        assert "SYNTH-OK" in _pose(picker).prompt

    def test_a_missing_index_is_scheduled(self):
        src = source()
        stale: list[str] = []
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([src]),
            index=FakeIndex(),
            on_stale=stale.append,
        )
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY
        assert stale == ["src-kb-a"]


class TestStuckAndRacingIndexes:
    def _picker(self, status, updated_at):
        src = source()
        stale: list[str] = []
        index = FakeIndex().add(
            src,
            [("1", "第1章", "ok")],
            {"1": [problem("1", "1. SYNTH")]},
            status=status,
            updated_at=updated_at,
        )
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([src]),
            index=index,
            on_stale=stale.append,
        )
        return picker, stale

    def test_a_failed_index_is_retried_only_after_the_retry_period(self, monkeypatch):
        now = 1_700_000_000.0
        monkeypatch.setattr(book_exercise, "time", SimpleNamespace(time=lambda: now))
        picker, stale = self._picker("failed", now - 60)
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY and stale == []
        picker, stale = self._picker("failed", now - 2 * 3600)
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY and stale == ["src-kb-a"]

    def test_a_build_left_running_past_the_timeout_is_redone(self, monkeypatch):
        now = 1_700_000_000.0
        monkeypatch.setattr(book_exercise, "time", SimpleNamespace(time=lambda: now))
        picker, stale = self._picker("building", now - 60)
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY and stale == []
        picker, stale = self._picker("building", now - 3 * 3600)
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY and stale == ["src-kb-a"]

    def test_a_rebuild_between_the_choice_and_the_problem_read_poses_nothing(self):
        src = source()
        index = FakeIndex().add(
            src, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH")]}, updated_at=100.0
        )
        original = index.problems

        def rebuilt_meanwhile(source_id, chapter_key):
            index.entries[source_id]["updated_at"] = 200.0
            return original(source_id, chapter_key)

        index.problems = rebuilt_meanwhile
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([src]),
            index=index,
        )
        assert _reason(picker) == BookExercisePicker.INDEX_NOT_READY


class TestLongChapterLists:
    def test_the_cut_keeps_the_chapters_nearest_the_learner_and_logs_the_count(self, caplog):
        src = source()
        chapters = [(str(n), f"SYNTH 章节 {n:03d}", "ok") for n in range(1, 201)]
        chapters[149] = ("150", "第1章 SYNTH 目标章", "ok")
        index = FakeIndex().add(src, chapters, {"150": [problem("1", "1. SYNTH-TARGET")]})
        jev = ChoiceJev()
        picker = BookExercisePicker(
            jev=jev, knowledge_bases=("kb-a",), exercise_sources=FakeSources([src]), index=index
        )
        with caplog.at_level("WARNING"):
            with pytest.raises(BookExerciseUnavailable):
                _pose(picker)
        labels = list(jev.bodies[0]["questions"]["chapter1"]["criteria"].values())
        assert len(labels) == BookExerciseConfig.MAX_CHAPTER_OPTIONS + 1
        assert "第1章 SYNTH 目标章" in labels
        assert "50 dropped" in caplog.text


class TestSelection:
    def _levels(self):
        return {
            "1": [
                problem("1", "1. SYNTH-L1 求 1+1 的值。", level=1),
                problem("2", "2. SYNTH-L3 求 3+4 的值。", level=3),
                problem("3", "3. SYNTH-L5 求 9*9 的值。", level=5),
            ]
        }

    @pytest.mark.parametrize(
        ("target", "marker"), [(1, "SYNTH-L1"), (3, "SYNTH-L3"), (4, "SYNTH-L"), (5, "SYNTH-L5")]
    )
    def test_the_level_nearest_the_target_is_picked(self, target, marker):
        picker, _jev, _index = _world([("1", "第1章", "ok")], self._levels())
        pending = _pose(picker, target=target)
        assert marker in pending.prompt
        if target == 4:
            assert pending.difficulty in {"3", "5"}

    def test_unposable_problems_are_skipped(self):
        picker, _jev, _index = _world(
            [("1", "第1章", "ok")],
            {"1": [problem("1", "1. SYNTH-SOLVED", posable=False), problem("2", "2. SYNTH-OPEN")]},
        )
        assert "SYNTH-OPEN" in _pose(picker).prompt

    def test_the_question_type_is_a_hard_filter(self):
        problems = {
            "1": [
                problem("1", "1. SYNTH-SHORT 求 3+4。"),
                problem("2", CHOICE_EXERCISE, answer="B"),
            ]
        }
        picker, _jev, _index = _world([("1", "第1章", "ok")], problems)
        assert _pose(picker, FakeRequest(question_type="choice")).question_type == "choice"
        picker, _jev, _index = _world(
            [("1", "第1章", "ok")], {"1": [problem("2", CHOICE_EXERCISE)]}
        )
        assert _reason(picker, FakeRequest(question_type="short")) == "no_exercise"

    def test_a_group_request_is_unsupported(self):
        picker, _jev, _index = _world([("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH")]})
        assert _reason(picker, FakeRequest(question_type="group")) == "unsupported_question_type"

    def test_exam_kind_sources_need_the_policy(self):
        src = source(kind="final_exam")
        index = FakeIndex().add(src, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH-EXAM")]})
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([src]),
            index=index,
        )
        assert _reason(picker) == BookExercisePicker.NO_SOURCES
        assert (
            "SYNTH-EXAM"
            in _pose(
                picker, FakeRequest(source_policy=FakePolicy(allow_exam_questions=True))
            ).prompt
        )

    def test_request_documents_narrow_the_sources(self):
        first, second = source(), source(source_id="src-b", document_key="doc-b")
        index = FakeIndex().add(first, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH-A")]})
        index.add(second, [("1", "第1章", "ok")], {"1": [problem("1", "1. SYNTH-B")]})
        jev = ChoiceJev()
        picker = BookExercisePicker(
            jev=jev,
            knowledge_bases=("kb-a",),
            exercise_sources=FakeSources([first, second]),
            index=index,
        )
        assert "SYNTH-B" in _pose(picker, FakeRequest(source_refs=[FakeRef("doc-b")])).prompt
        assert len(jev.bodies[0]["questions"]["chapter1"]["criteria"]) == 2


class TestSeenExercises:
    """A card the learner already met is not posed again as a new one."""

    @staticmethod
    def _exercise_id(number: str, stem: str) -> str:
        return ExerciseCandidate(
            rank=int(number),
            chunk_id=f"chunk-{number}",
            text=stem,
            document_key="doc-book",
            page_index=30,
            label=number,
            chapter="第1章 SYNTH",
        ).exercise_id

    @pytest.mark.parametrize("kind", ["answer_shown", "attempted", "skipped"])
    def test_each_kind_of_seen_exercise_is_excluded(self, kind):
        # The seen exercise is the one nearest the target, so it would be picked without the exclusion.
        fresh = problem("1", "1. SYNTH-FRESH 求 3+4 的值。", answer="7", level=1)
        seen = problem("2", "2. SYNTH-SEEN 求 5+6 的值。", answer="11", level=5)
        seen_id = self._exercise_id("2", seen["stem"])
        history = FakeExerciseHistory(
            answer_shown={seen_id} if kind == "answer_shown" else frozenset(),
            attempted={seen_id: 10.0} if kind == "attempted" else {},
            skipped={seen_id} if kind == "skipped" else frozenset(),
        )
        picker, _jev, _index = _world(
            [("1", "第1章 SYNTH", "ok")], {"1": [fresh, seen]}, exercise_history=history
        )
        assert "SYNTH-FRESH" in _pose(picker, target=5).prompt
        assert history.reads == 1

    def test_all_seen_falls_back_to_the_least_recently_practised_without_the_answer_shown(self):
        first = problem("1", "1. SYNTH-FIRST 求 1+1 的值。", answer="2")
        second = problem("2", "2. SYNTH-SECOND 求 2+2 的值。", answer="4")
        shown = problem("3", "3. SYNTH-SHOWN 求 3+3 的值。", answer="6")
        skipped = problem("4", "4. SYNTH-SKIPPED 求 4+4 的值。", answer="8")
        history = FakeExerciseHistory(
            answer_shown={self._exercise_id("3", shown["stem"])},
            attempted={
                self._exercise_id("1", first["stem"]): 200.0,
                self._exercise_id("2", second["stem"]): 100.0,
                # An answer already shown keeps the item out of the fallback, however long ago it was done.
                self._exercise_id("3", shown["stem"]): 10.0,
            },
            skipped={self._exercise_id("4", skipped["stem"])},
        )
        picker, _jev, _index = _world(
            [("1", "第1章 SYNTH", "ok")],
            {"1": [first, second, shown, skipped]},
            exercise_history=history,
        )
        pending = _pose(picker)
        assert "SYNTH-SECOND" in pending.prompt
        assert pending.provenance["exercise_id"] == self._exercise_id("2", second["stem"])

    def test_an_answer_shown_exercise_is_never_posed_even_when_everything_else_is_skipped(self):
        shown = problem("1", "1. SYNTH-SHOWN 求 3+3 的值。", answer="6")
        skipped = problem("2", "2. SYNTH-SKIPPED 求 4+4 的值。", answer="8")
        shown_id = self._exercise_id("1", shown["stem"])
        history = FakeExerciseHistory(
            answer_shown={shown_id},
            attempted={shown_id: 1.0},
            skipped={self._exercise_id("2", skipped["stem"])},
        )
        picker, _jev, _index = _world(
            [("1", "第1章 SYNTH", "ok")], {"1": [shown, skipped]}, exercise_history=history
        )
        assert _reason(picker) == BookExercisePicker.CHAPTER_EXHAUSTED
        assert BookExercisePicker.CHAPTER_EXHAUSTED not in BookExercisePicker.NOT_CONFIGURED

    def test_a_chapter_whose_answers_were_seen_is_exhausted_without_the_fallback(self):
        fresh = problem("1", "1. SYNTH-FRESH 求 3+4 的值。", answer="7")
        practised = problem("2", "2. SYNTH-PRACTISED 求 5+6 的值。", answer="11")
        history = FakeExerciseHistory(
            attempted={self._exercise_id("2", practised["stem"]): 100.0},
            answers_seen_chapters={("doc-book", "1")},
        )
        picker, _jev, _index = _world(
            [("1", "第1章 SYNTH", "ok")], {"1": [fresh, practised]}, exercise_history=history
        )
        assert _reason(picker) == BookExercisePicker.CHAPTER_EXHAUSTED


class TestCard:
    def test_the_answer_reference_is_a_location_in_the_answer_book(self):
        pending = _pose(single_exercise_picker("1. SYNTH 求 3+4 的值。", "答案 7"))
        assert pending.expected_answer == "7"
        assert pending.provenance["answer_ref"] == {"document_key": "doc-solutions", "page": 5}
        assert pending.provenance["difficulty_source"] == "jev"
        assert pending.provenance["exercise_id"].startswith("bx-")

    def test_no_answer_means_practice_only_and_ungraded(self):
        pending = _pose(single_exercise_picker(CHOICE_EXERCISE, ""))
        assert pending.expected_answer == ""
        assert pending.grading_profile["gradable"] is False
        assert pending.provenance["practice_only"] is True
        verdict, _reason = exact_with_reason(pending, "A")
        assert verdict is not None and verdict.result == "ungraded"

    def test_unresolved_choice_key_is_ungraded(self):
        pending = _pose(single_exercise_picker(CHOICE_EXERCISE, "因为乙成立，所以选第二个。"))
        assert pending.question_type == "choice" and pending.expected_answer
        assert pending.grading_profile["gradable"] is False

    def test_a_resolved_choice_key_counts(self):
        pending = _pose(single_exercise_picker(CHOICE_EXERCISE, "答案 B. 因为乙成立"))
        assert pending.expected_answer == "B"
        assert pending.grading_profile["route"] == "exact"
        assert "practice_only" not in pending.provenance

    @pytest.mark.parametrize(
        ("stem", "answer", "route", "counts"),
        [
            ("4. 证明：对任意正整数 n，n(n+1) 是偶数。", "由奇偶性分类讨论得证。", "proof", False),
            ("5. 讨论二次函数图像的性质并说明理由。", "开口向上，对称轴为 x=1。", "essay", False),
            ("6. 求 3+4 的值。", "7", "numeric", True),
            ("8. 已知 a=3，b=4。（1）求 a+b；（2）求 a*b。", "7", "essay", False),
        ],
    )
    def test_only_deterministic_routes_count(self, stem, answer, route, counts):
        pending = _pose(single_exercise_picker(stem, answer))
        assert pending.grading_profile["route"] == route
        assert ("practice_only" not in pending.provenance) is counts

    def test_the_request_can_force_practice_only(self):
        pending = _pose(
            single_exercise_picker("6. 求 3+4 的值。", "7"), FakeRequest(practice_only=True)
        )
        assert pending.provenance["practice_only"] is True

    def test_the_public_card_carries_no_server_side_fields(self):
        from deeptutor.learning.pending import public_pending_question

        pending = _pose(single_exercise_picker("6. 求 3+4 的值。", "答案 SYNTH-ANSWER-7 7"))
        payload = json.dumps(public_pending_question(pending), ensure_ascii=False, default=str)
        for forbidden in (
            "answer_ref",
            "expected_answer",
            "provenance",
            "SYNTH-ANSWER-7",
            "doc-solutions",
        ):
            assert forbidden not in payload


class TestPieces:
    @pytest.mark.parametrize("answer", ["3.2 米每秒", "15牛顿", "9.8 m/s^2", "42"])
    def test_numeric_answers_allow_a_chinese_unit(self, answer):
        assert AnswerShape.is_numeric(answer)

    @pytest.mark.parametrize(
        "answer", ["第3题正确的是甲乙丙丁戊己庚辛壬癸", "因为速度变大", "牛顿 3"]
    )
    def test_prose_is_not_numeric(self, answer):
        assert not AnswerShape.is_numeric(answer)

    def test_a_function_call_in_the_stem_is_not_a_sub_question(self):
        assert GradingRoutes.asks_single_quantity("求 f(1) 的值，其中 f(x)=x+2。")
        assert not GradingRoutes.asks_single_quantity("求 f(1) 的值。（2）求 f(2) 的值。")

    def test_the_exercise_id_depends_on_page_and_document(self):
        def candidate(page=30, document="doc-book"):
            return ExerciseCandidate.from_row(
                1, {"text": "6. 求定义域。", "document_key": document, "page_index": page}
            )

        base = candidate().exercise_id
        assert candidate(page=31).exercise_id != base
        assert candidate(document="doc-other").exercise_id != base
        assert candidate().exercise_id == base

    def test_the_proof_marker_list_has_no_doubled_space(self):
        assert all("  " not in marker for marker in BookExerciseConfig.PROOF_MARKERS)


class TestProductionReaders:
    def test_a_missing_bank_has_no_sources_and_no_index(self, tmp_path):
        assert QuestionBankExerciseSources(tmp_path / "absent.sqlite3").read(["kb-a"]) == []
        assert QuestionBankExerciseIndex(tmp_path / "absent.sqlite3").index(["s"]) == {}
        assert QuestionBankExerciseIndex(tmp_path / "absent.sqlite3").problems("s", "1") == []

    def test_a_real_bank_yields_its_registered_sources_with_kind(self, tmp_path):
        from deeptutor.learning.qbank.store import QuestionBankStore

        store = QuestionBankStore(tmp_path / "bank.sqlite3")
        store.add_source(
            "on",
            name="SYNTH 书",
            kind="workbook",
            kb_name="kb-a",
            document_key="on.pdf",
            enabled=True,
            license_name="SYNTH-OWN-WORK",
            exercises_include_answers=True,
            answer_page_index_ranges=[[8, 9]],
        )
        store.set_chapter_spans("on", {"3": (10, 20)})
        rows = QuestionBankExerciseSources(store.path).read(["kb-a"])
        assert len(rows) == 1
        row = rows[0]
        assert (row.source_id, row.document_key, row.kind, row.name) == (
            "on",
            "on.pdf",
            "workbook",
            "SYNTH 书",
        )
        assert (
            row.include_answers is True
            and row.answer_pages == ((8, 9),)
            and dict(row.chapter_spans) == {"3": (10, 20)}
        )

    def test_picker_poses_from_restarted_numbering_chapter_with_distinct_section_ids(
        self, tmp_path
    ):
        from deeptutor.learning.exercise_index import (
            ExerciseIndexBuilder,
            IndexTarget,
            MarkdownBook,
        )
        from deeptutor.learning.qbank.store import QuestionBankStore
        from tests.learning.exercise_fakes import ScriptedWriter

        class _Books:
            def __init__(self, book):
                self._book = book

            def read(self, kb_name, document_key):
                return self._book

        store = QuestionBankStore(tmp_path / "bank.sqlite3")
        store.add_source(
            "src-restart",
            name="SYNTH Restart Book",
            kind="textbook",
            kb_name="kb-a",
            document_key="doc-restart",
            enabled=True,
            license_name="SYNTH-OWN-WORK",
        )
        pages = {
            0: "# Chapter 1 SYNTH\n## 1.A\n1. SYNTH 1A-1 求甲\n2. SYNTH 1A-2 求乙\n## 1.B\n1. SYNTH 1B-1 求丙",
            1: "# Chapter 2 SYNTH\nSYNTH prose",
        }
        book = MarkdownBook.load(pages, document_key="doc-restart")
        rules = {"block_mode": "whole_chapter", "problem_number": r"^(\d+)\."}
        builder = ExerciseIndexBuilder(
            store=store,
            books=_Books(book),
            writer=ScriptedWriter([{"tool": "submit_rules", "args": {"rules": rules}}]),
        )
        summary = asyncio.run(
            builder.build(
                IndexTarget(source_id="src-restart", kb_name="kb-a", document_key="doc-restart")
            )
        )
        assert summary["chapters"] == 1 and summary["problems"] == 3

        rows = QuestionBankStore.read_exercise_problems(store.path, "src-restart", "1")
        assert [r["number"] for r in rows] == ["1.A:1", "1.A:2", "1.B:1"]
        picker = BookExercisePicker(
            jev=ChoiceJev(),
            knowledge_bases=("kb-a",),
            exercise_sources=QuestionBankExerciseSources(store.path),
            index=QuestionBankExerciseIndex(store.path),
            rng=random.Random(0),
        )
        pending = _pose(picker)
        assert pending.provenance["document_key"] == "doc-restart"
        assert "SYNTH 1" in pending.prompt

        c_a = ExerciseCandidate(
            rank=1,
            chunk_id="c1",
            text="1. SYNTH 题干",
            document_key="doc-restart",
            page_index=0,
            label="1.A:1",
        )
        c_b = ExerciseCandidate(
            rank=3,
            chunk_id="c1",
            text="1. SYNTH 题干",
            document_key="doc-restart",
            page_index=0,
            label="1.B:1",
        )
        assert c_a.exercise_id != c_b.exercise_id
