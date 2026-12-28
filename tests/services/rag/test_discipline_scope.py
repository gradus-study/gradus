"""Scope parsing, the lanes' scope board, book labels and the stop rule's inputs."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from deeptutor.services.rag.pipelines.library_search import discipline_scope as scope_module
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    FINE_PROMPT_LIMIT,
    MAIN_DISCIPLINES,
    TRACE_REASON_CHARS,
    BookLabels,
    LaneScope,
    ScopeBoard,
    ScopeCatalog,
)

META = {
    "calc.pdf": {
        "discipline": "math",
        "fine_discipline": "analysis",
        "bib": {"display_label": "Calculus.pdf"},
    },
    "dsp.pdf": {
        "discipline": "signal"
    },  # an old label: engineering by the course matcher, fine "signal"
    "rtl.pdf": {"discipline": "fpga"},
    "anat.pdf": {"discipline": "medicine"},
    "contest.pdf": {"discipline": "contest"},
    "plain.pdf": {},
}


def _catalog():
    return ScopeCatalog({key: BookLabels.of(key, entry) for key, entry in META.items()})


def _fake_clock(monkeypatch, now: float = 100.0):
    clock = SimpleNamespace(now=now)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(scope_module, "time", clock)
    return clock


def test_the_main_vocabulary_is_the_course_vocabulary():
    from deeptutor.learning.course_models import CourseVocabulary

    assert MAIN_DISCIPLINES == CourseVocabulary.DISCIPLINES and len(MAIN_DISCIPLINES) == 7


def test_book_labels_new_and_old_style():
    assert BookLabels.of("calc.pdf", META["calc.pdf"]).tag() == "math/analysis"
    assert BookLabels.of("calc.pdf", META["calc.pdf"]).title == "Calculus"
    dsp = BookLabels.of("dsp.pdf", META["dsp.pdf"])
    assert (dsp.main, dsp.fine) == ("engineering", "signal")
    anat = BookLabels.of("anat.pdf", META["anat.pdf"])
    assert (anat.main, anat.fine) == ("medical", "medicine")
    contest = BookLabels.of("contest.pdf", META["contest.pdf"])
    assert (contest.main, contest.fine) == ("", "contest")
    assert BookLabels.of("plain.pdf", META["plain.pdf"]).tag() == ""
    assert (
        BookLabels.of("math.pdf", {"discipline": "math"}).tag() == "math"
    )  # a main label has no fine part


def test_load_book_labels_reads_doc_meta(tmp_path):
    (tmp_path / "doc_meta.json").write_text(json.dumps(META), encoding="utf-8")
    labels = BookLabels.load(tmp_path)
    assert set(labels) == set(META) and labels["rtl.pdf"].main == "engineering"
    assert BookLabels.load(tmp_path / "missing") == {}


def test_additional_pairs_scope_counts_prompts_and_fixed_course(tmp_path):
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    meta = {
        "intro.pdf": {
            "discipline": "signal",
            "bib": {"title": "Intro probability"},
            "also_labels": [
                {"main": "math", "fine": "概率论"},
                {"main": "math", "fine": "概率论"},
                {"main": "math", "fine": "随机过程"},
                {"main": "physics", "fine": "随机过程"},
            ],
        },
        "plain.pdf": {"discipline": "signal"},
    }
    (tmp_path / "doc_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    labels = BookLabels.load(tmp_path)
    catalog = ScopeCatalog(labels)
    assert labels["intro.pdf"].tag() == "engineering/signal"
    assert labels["intro.pdf"].title == "Intro probability"
    assert catalog.raw_names(["intro.pdf"]) == ["signal", "engineering"]
    assert len(labels["intro.pdf"].pairs()) == 4
    assert catalog.keys_for(LaneScope(main=("engineering",))) == ["intro.pdf", "plain.pdf"]
    assert catalog.keys_for(LaneScope(main=("math",))) == ["intro.pdf"]
    assert catalog.keys_for(LaneScope(fine=("概率论",))) == ["intro.pdf"]
    assert catalog.keys_for(
        LaneScope(main=("math", "engineering", "physics"), fine=("概率论", "signal"))
    ) == ["intro.pdf", "plain.pdf"]
    assert catalog.main_counts == {"engineering": 2, "math": 1, "physics": 1}
    assert catalog.fine_counts == {"signal": 2, "概率论": 1, "随机过程": 1}
    assert catalog.fine_counts_under("math") == {"概率论": 1, "随机过程": 1}
    assert catalog.fine_counts_under("physics") == {"随机过程": 1}
    prompt = "\n".join(catalog.prompt_lines())
    assert "math (1 books)" in prompt and "概率论 (1)" in prompt

    board = ScopeBoard(catalog, given=GivenDiscipline(main="math", source="course"))
    board.begin_round(1, ["en"])
    board.post(1, "en", catalog.parse({"fine": ["概率论", "signal"]}))
    scope = board.final_scope()
    assert scope.main == ("math",) and scope.fine == ("概率论",)
    assert catalog.keys_for(scope) == ["intro.pdf"]
    assert board.course_mains() == ["math"]
    assert "概率论 (1)" in "\n".join(board.prompt_lines(1))


def test_secondary_keys_require_an_additional_match_and_no_primary_match():
    catalog = ScopeCatalog(
        {
            "secondary.pdf": BookLabels.of(
                "secondary.pdf",
                {
                    "discipline": "signal",
                    "also_labels": [{"main": "math", "fine": "概率论"}],
                },
            ),
            "primary.pdf": BookLabels.of(
                "primary.pdf",
                {
                    "discipline": "math",
                    "also_labels": [{"main": "math", "fine": "概率论"}],
                },
            ),
            "fine_primary.pdf": BookLabels.of(
                "fine_primary.pdf",
                {
                    "discipline": "signal",
                    "fine_discipline": "概率论",
                    "also_labels": [{"main": "math", "fine": "概率论"}],
                },
            ),
        }
    )
    scope = LaneScope(main=("math",), fine=("概率论",))

    assert catalog.secondary_keys_for(scope) == ["secondary.pdf"]
    assert catalog.secondary_keys_for(LaneScope()) == []

    record = ScopeBoard(catalog).record(1)
    record.n_secondary = 1
    assert record.to_trace()["n_secondary"] == 1


def test_unknown_additional_main_is_logged_and_ignored(caplog):
    primary = {"discipline": "signal"}
    label = BookLabels.of(
        "intro.pdf",
        {
            **primary,
            "also_labels": [
                {"main": "astrology", "fine": "stars"},
                {"main": "medicine", "fine": "legacy alias is not a main"},
                {"main": ["math"], "fine": "malformed"},
                {"main": "math", "fine": 12},
                None,
            ],
        },
    )
    assert label == BookLabels.of("intro.pdf", primary)
    assert "unknown main" in caplog.text and "astrology" in caplog.text
    assert ScopeCatalog({"intro.pdf": label}).keys_for(LaneScope(main=("math",))) == []


def test_catalog_selects_books_by_main_or_fine_label():
    catalog = _catalog()
    assert catalog.keys_for(LaneScope(("engineering",), ())) == ["dsp.pdf", "rtl.pdf"]
    assert catalog.keys_for(LaneScope((), ("signal",))) == ["dsp.pdf"]
    assert catalog.keys_for(LaneScope(("math",), ("fpga",))) == ["calc.pdf", "rtl.pdf"]
    assert catalog.keys_for(LaneScope()) == []
    assert catalog.usable() and not ScopeCatalog({"a": BookLabels.of("a", {})}).usable()
    assert catalog.raw_names(["dsp.pdf", "calc.pdf"]) == [
        "signal",
        "engineering",
        "analysis",
        "math",
    ]


def test_one_label_group_is_usable_when_given_decided():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    single = ScopeCatalog({"guide.pdf": BookLabels.of("guide.pdf", {"discipline": "engineering"})})
    assert not single.usable()
    assert not single.usable(GivenDiscipline.of({"main": "physics", "source": "none"}))
    assert single.usable(GivenDiscipline.of({"main": "physics", "source": "course"}))


def test_scope_parse_valid_missing_out_of_range_non_object_and_empty():
    catalog = _catalog()
    ok = catalog.parse(
        {"main": ["math", "engineering"], "fine": ["signal"], "reason": "  because \n of it "}
    )
    assert (
        ok.main == ("math", "engineering")
        and ok.fine == ("signal",)
        and ok.reason == "because of it"
    )
    assert not ok.parse_failed and not ok.empty
    missing = catalog.parse({"main": ["math"]})  # no fine, no reason: still a scope
    assert missing.main == ("math",) and missing.fine == () and not missing.parse_failed
    out_of_range = catalog.parse(
        {"main": ["math", "astrology", "medicine"], "fine": ["fpga", "nonexistent"]}
    )
    assert out_of_range.main == ("math",)  # ``medicine`` is a fine label, not a main discipline
    assert out_of_range.fine == ("fpga",)
    for junk in (None, "math", ["math"], 3):
        scope = catalog.parse(junk)
        assert scope.parse_failed and scope.empty
    empty = catalog.parse({"main": [], "fine": [], "reason": ""})
    assert empty.empty and not empty.parse_failed  # an explicit "no preference"
    assert catalog.parse({"main": "math", "fine": None}).main == ("math",)


def test_union_adds_scopes_and_an_empty_scope_adds_nothing():
    union = LaneScope.union(
        [LaneScope(("math",), ("a",)), LaneScope(), LaneScope(("math", "cs"), ("b",))]
    )
    assert union.main == ("math", "cs") and union.fine == ("a", "b")
    assert LaneScope.union([]).empty


def test_board_waits_for_both_lanes_and_applies_the_union_once():
    async def go():
        applied = []
        board = ScopeBoard(_catalog(), on_scope=applied.append)
        board.begin_round(1, ["en", "zh"])
        order = []

        async def lane(language, scope, delay):
            if delay:
                await release_other.wait()
            board.post(1, language, scope)
            if language == "en":
                release_other.set()
            order.append(("posted", language))
            await board.settle(1)
            order.append(("settled", language))

        release_other = asyncio.Event()
        other = asyncio.create_task(lane("zh", LaneScope((), ("signal",), "z"), 0.05))
        await asyncio.sleep(0)
        await asyncio.gather(
            lane("en", LaneScope(("math",), (), "e"), 0.0),
            other,
        )
        return applied, order, board

    applied, order, board = asyncio.run(go())
    assert len(applied) == 1 and applied[0].main == ("math",) and applied[0].fine == ("signal",)
    assert order.index(("settled", "en")) > order.index(("posted", "zh"))  # en waited for zh
    entry = board.to_trace()[0]
    assert entry["reason"] == {"en": "e", "zh": "z"} and entry["scope"] == {
        "main": ["math"],
        "fine": ["signal"],
    }


def test_a_lane_that_gives_no_scope_does_not_block_the_round():
    async def go():
        board = ScopeBoard(_catalog())
        board.begin_round(1, ["en", "zh"])
        board.post(1, "en", LaneScope(("math",)))
        board.post(1, "zh", None)
        return await asyncio.wait_for(board.settle(1), 1.0)

    assert asyncio.run(go()).main == ("math",)


def test_settle_gives_up_when_a_lane_is_cancelled_before_it_posts(monkeypatch):
    clock = _fake_clock(monkeypatch)

    async def go():
        board = ScopeBoard(_catalog())
        board.begin_round(1, ["en", "zh"])

        async def cancelled_lane():
            await asyncio.Event().wait()
            board.post(1, "zh", LaneScope(("physics",)))

        task = asyncio.create_task(cancelled_lane())
        task.cancel()  # cancelled before its first step: it never posts
        board.post(1, "en", LaneScope(("math",)))
        deadline = clock.now + 100.0
        clock.now = deadline + 1.0
        scope = await board.settle(1, deadline)
        await asyncio.gather(task, return_exceptions=True)
        return scope, board

    scope, board = asyncio.run(go())
    assert scope.main == ("math",)  # the posted lane's scope is the round's scope
    assert board.record(1).scopes.keys() == {"en"}


def test_settle_without_a_deadline_still_waits_for_the_other_lane():
    async def go():
        board = ScopeBoard(_catalog())
        board.begin_round(1, ["en", "zh"])
        board.post(1, "en", LaneScope(("math",)))

        async def post_later():
            await asyncio.sleep(0)
            board.post(1, "zh", LaneScope((), ("signal",)))

        task = asyncio.create_task(post_later())
        scope = await board.settle(1)
        await task
        return scope

    scope = asyncio.run(go())
    assert scope.main == ("math",) and scope.fine == ("signal",)


def test_a_post_after_a_settle_timeout_does_not_change_the_union_or_fire_on_scope_again(
    monkeypatch,
):
    clock = _fake_clock(monkeypatch)

    async def go():
        applied = []
        board = ScopeBoard(_catalog(), on_scope=applied.append)
        board.begin_round(1, ["en", "zh"])
        board.post(1, "en", LaneScope(("math",)))
        deadline = clock.now + 1.0
        clock.now = deadline + 1.0
        scope = await board.settle(1, deadline)
        board.post(1, "zh", LaneScope((), ("signal",)))
        return scope, applied, board

    scope, applied, board = asyncio.run(go())
    assert scope.main == ("math",) and scope.fine == ()
    assert len(applied) == 1 and applied[0].main == ("math",)
    assert board.record(1).union.main == ("math",)
    assert board.to_trace()[0]["scope"] == {"main": ["math"], "fine": []}


def test_no_progress_needs_the_same_sufficiency_and_the_same_scope():
    board = ScopeBoard(_catalog())
    for number, (scope, sufficient, sig) in enumerate(
        [
            (LaneScope(("math",)), False, (("a", 1.5),)),
            (LaneScope(("math",)), False, (("a", 1.5),)),
            (LaneScope(("math",)), False, (("a", 1.5), ("b", 2.1))),
            (LaneScope(("cs",)), False, (("a", 1.5), ("b", 2.1))),
        ],
        start=1,
    ):
        board.begin_round(number, ["en"])
        board.post(number, "en", scope)
        board.record(number).sufficient = sufficient
        board.record(number).evidence_signature = sig
    assert not board.no_progress(1)
    assert board.no_progress(2)  # same scope, same sufficiency verdict, same evidence
    assert not board.no_progress(3)  # new candidate/score discovered -> allow round 3
    assert not board.no_progress(4)  # the scope changed


def test_prompt_lines_carry_catalog_hint_and_the_previous_round():
    board = ScopeBoard(_catalog(), {"learned_disciplines": ["physics"]})
    text = "\n".join(board.prompt_lines(1))
    assert (
        "math (1 books)" in text
        and "signal (1)" in text
        and "Learner" in text
        and "Previous round" not in text
    )
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math",)))
    board.record(1).sufficient = False
    board.best_lines = ["Book [math/analysis] | §1.1 | score 1.5 | short excerpt"]
    board.begin_round(2, ["en"])
    second = "\n".join(board.prompt_lines(2))
    assert (
        "not sufficient" in second
        and "Book [math/analysis]" in second
        and '"main": ["math"]' in second
    )


def test_prompt_lines_reflect_previous_sufficiency_state():
    for verdict, expected in (
        (False, "the previous round was not sufficient"),
        (
            True,
            "the previous round was judged sufficient, but the candidate quality gate did not pass",
        ),
        (None, "the previous round sufficiency verdict was unavailable"),
    ):
        board = ScopeBoard(_catalog())
        board.begin_round(1, ["en"])
        board.post(1, "en", LaneScope(("math",)))
        board.record(1).sufficient = verdict
        board.best_lines = ["Book [math/analysis] | §1.1 | score 1.5 | short excerpt"]
        board.begin_round(2, ["en"])
        text = "\n".join(board.prompt_lines(2))
        assert expected in text
        if verdict is not False:
            assert "not sufficient" not in text


@pytest.mark.parametrize(
    "value", ["math", "cs", "engineering", "physics", "chemistry", "medical", "other"]
)
def test_every_main_discipline_is_a_valid_scope_name(value):
    assert _catalog().parse({"main": [value]}).main == (value,)


def test_other_is_a_selectable_main_discipline_for_books_outside_the_six():
    labels = {
        "econ.pdf": BookLabels.of(
            "econ.pdf", {"discipline": "other", "fine_discipline": "economics"}
        ),
        "law.pdf": BookLabels.of("law.pdf", {"discipline": "other"}),
    }
    assert labels["econ.pdf"].main == "other" and labels["econ.pdf"].fine == "economics"
    assert labels["law.pdf"].main == "other" and labels["law.pdf"].fine == ""
    catalog = ScopeCatalog(labels)
    assert catalog.main_counts == {"other": 2}
    assert catalog.keys_for(LaneScope(("other",), ())) == ["econ.pdf", "law.pdf"]
    assert catalog.parse({"main": ["other"]}).main == ("other",)


def test_the_prompt_bounds_the_number_and_length_of_fine_labels():
    labels = {
        f"book-{index:03d}.pdf": BookLabels.of(
            f"book-{index:03d}.pdf",
            {
                "discipline": "math",
                "fine_discipline": "a" * 60 if index == 0 else f"fine_{index:03d}",
            },
        )
        for index in range(FINE_PROMPT_LIMIT + 20)
    }
    text = "\n".join(ScopeCatalog(labels).prompt_lines())
    assert text.count(" (1)") == FINE_PROMPT_LIMIT
    assert "a" * 40 in text and "a" * 41 not in text
    assert f"+{FINE_PROMPT_LIMIT + 20 - FINE_PROMPT_LIMIT} rarer labels not shown" in text


def test_an_unknown_learner_hint_is_treated_as_absent():
    """"信号与系统" does not normalize, so it must not become a course main."""
    board = ScopeBoard(_catalog(), {"course_discipline": "信号与系统"})
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math",), ()))
    assert not board.has_fixed_course()
    assert board.course_mains() == ["math"]  # falls back to H2's round-one mains


def test_without_a_hint_round_one_mains_are_frozen_for_later_rounds():
    board = ScopeBoard(_catalog())
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math",), ()))
    board.begin_round(2, ["en"])
    board.post(2, "en", LaneScope(("physics",), ()))
    assert board.course_mains() == ["math"]


def test_given_discipline_pins_the_course_through_later_rounds_and_legacy_hint_is_ignored():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    hint_board = ScopeBoard(_catalog(), {"course_discipline": "physics"})
    hint_board.begin_round(1, ["en"])
    hint_board.post(1, "en", LaneScope(("math",), ()))
    assert not hint_board.has_fixed_course()
    assert hint_board.course_mains() == ["math"]

    board = ScopeBoard(
        _catalog(), given=GivenDiscipline.of({"main": "physics", "source": "course"})
    )
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math",), ()))
    assert board.course_mains() == ["physics"]
    assert board.has_fixed_course()


def test_the_trace_reason_is_truncated_to_one_line():
    board = ScopeBoard(_catalog())
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math",), (), "x" * 200))
    assert len(board.to_trace()[0]["reason"]["en"]) == TRACE_REASON_CHARS


def _cross_catalog() -> ScopeCatalog:
    return ScopeCatalog(
        {
            "math.pdf": BookLabels.of("math.pdf", {"discipline": "math", "fine_discipline": "ode"}),
            "phys.pdf": BookLabels.of(
                "phys.pdf", {"discipline": "physics", "fine_discipline": "mechanics"}
            ),
            "cs.pdf": BookLabels.of(
                "cs.pdf", {"discipline": "cs", "fine_discipline": "algorithms"}
            ),
            "chem.pdf": BookLabels.of(
                "chem.pdf", {"discipline": "chemistry", "fine_discipline": "kinetics"}
            ),
        }
    )


def test_given_main_with_zero_extra_mains_keeps_only_given():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math",), ("ode",), "pure math question"))
    assert board.record(1).union.main == ("math",)
    assert board.record(1).union.fine == ("ode",)
    assert board.course_mains() == ["math"]


def test_given_main_with_one_valid_extra_main_and_reason_is_adopted():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "jev"})
    )
    board.begin_round(1, ["en"])
    board.post(
        1,
        "en",
        LaneScope(
            ("math", "physics"), ("ode", "mechanics"), "damped pendulum models physics with ODEs"
        ),
    )
    assert board.record(1).union.main == ("math", "physics")
    assert board.record(1).union.fine == ("ode", "mechanics")
    assert board.course_mains() == ["math", "physics"]
    trace = board.to_trace()[0]
    assert trace["scope"]["main"] == ["math", "physics"]
    assert trace["reason"] == {"en": "damped pendulum models physics with ODEs"}
    assert trace["main_given"] == "math"


def test_given_main_truncates_more_than_one_extra_main_to_first():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "keyword"})
    )
    board.begin_round(1, ["en"])
    board.post(
        1,
        "en",
        LaneScope(
            ("math", "physics", "cs", "chemistry"),
            ("ode", "mechanics", "algorithms"),
            "multi-field",
        ),
    )
    assert board.record(1).union.main == ("math", "physics")
    assert board.record(1).union.fine == ("ode", "mechanics")
    assert board.course_mains() == ["math", "physics"]


def test_given_main_rejects_extra_main_when_reason_is_empty():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math", "physics"), ("ode", "mechanics"), "   "))
    assert board.record(1).union.main == ("math",)
    assert board.record(1).union.fine == ("ode",)
    assert board.course_mains() == ["math"]


def test_given_main_filters_fine_labels_outside_adopted_mains():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    board.begin_round(1, ["en"])
    board.post(
        1,
        "en",
        LaneScope(
            ("math", "physics"), ("ode", "mechanics", "algorithms", "kinetics"), "needs physics"
        ),
    )
    assert board.record(1).union.main == ("math", "physics")
    assert board.record(1).union.fine == ("ode", "mechanics")


def test_dual_lane_cross_discipline_union_caps_at_two_and_strips_dropped_fine():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    board.begin_round(1, ["zh", "en"])
    board.post(1, "zh", LaneScope(("math", "physics"), ("ode", "mechanics"), "needs physics"))
    board.post(1, "en", LaneScope(("math", "cs"), ("ode", "algorithms"), "needs cs"))
    union = board.record(1).union
    assert len(union.main) == 2
    assert union.main == ("math", "cs")
    assert union.fine == ("ode", "algorithms")
    assert "mechanics" not in union.fine
    assert board.course_mains() == ["math", "cs"]


def test_dual_lane_cross_discipline_union_is_order_independent():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    zh_scope = LaneScope(("math", "physics"), ("ode", "mechanics"), "needs physics")
    en_scope = LaneScope(("math", "cs"), ("ode", "algorithms"), "needs cs")

    first = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    first.begin_round(1, ["zh", "en"])
    first.post(1, "zh", zh_scope)
    first.post(1, "en", en_scope)

    second = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    second.begin_round(1, ["zh", "en"])
    second.post(1, "en", en_scope)
    second.post(1, "zh", zh_scope)

    assert first.record(1).union == second.record(1).union
    assert first.course_mains() == second.course_mains() == ["math", "cs"]


def test_multi_round_switching_extra_main_updates_final_scope_and_course_mains():
    from deeptutor.services.rag.pipelines.library_search.discipline_scope import GivenDiscipline

    board = ScopeBoard(
        _cross_catalog(), given=GivenDiscipline.of({"main": "math", "source": "course"})
    )
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math", "physics"), ("ode", "mechanics"), "round 1 physics"))
    assert board.final_scope().main == ("math", "physics")
    assert board.course_mains() == ["math", "physics"]

    board.begin_round(2, ["en"])
    board.post(2, "en", LaneScope(("math", "cs"), ("ode", "algorithms"), "round 2 cs"))
    assert board.final_scope().main == ("math", "cs")
    assert board.final_scope().fine == ("ode", "algorithms")
    assert board.course_mains() == ["math", "cs"]


def test_without_given_single_lane_caps_three_mains_to_two():
    catalog = _cross_catalog()
    board = ScopeBoard(catalog)
    board.begin_round(1, ["en"])
    board.post(1, "en", LaneScope(("math", "physics", "cs"), ("ode", "mechanics", "algorithms")))
    union = board.record(1).union
    assert len(union.main) == 2
    assert union.main == ("cs", "math")
    assert union.fine == ("ode", "algorithms")
    assert "mechanics" not in union.fine
    assert board.course_mains() == ["cs", "math"]


def test_without_given_dual_lane_caps_at_two_is_order_independent():
    catalog = ScopeCatalog(
        {
            "math.pdf": BookLabels.of("math.pdf", {"discipline": "math", "fine_discipline": "ode"}),
            "phys1.pdf": BookLabels.of(
                "phys1.pdf", {"discipline": "physics", "fine_discipline": "mechanics"}
            ),
            "phys2.pdf": BookLabels.of(
                "phys2.pdf", {"discipline": "physics", "fine_discipline": "optics"}
            ),
            "cs.pdf": BookLabels.of(
                "cs.pdf", {"discipline": "cs", "fine_discipline": "algorithms"}
            ),
        }
    )
    zh_scope = LaneScope(("math", "physics"), ("ode", "mechanics"))
    en_scope = LaneScope(("math", "cs"), ("ode", "algorithms"))

    first = ScopeBoard(catalog)
    first.begin_round(1, ["zh", "en"])
    first.post(1, "zh", zh_scope)
    first.post(1, "en", en_scope)

    second = ScopeBoard(catalog)
    second.begin_round(1, ["zh", "en"])
    second.post(1, "en", en_scope)
    second.post(1, "zh", zh_scope)

    assert first.record(1).union == second.record(1).union
    assert first.record(1).union.main == ("math", "physics")
    assert first.record(1).union.fine == ("ode", "mechanics")
    assert "algorithms" not in first.record(1).union.fine
    assert first.course_mains() == second.course_mains() == ["math", "physics"]
