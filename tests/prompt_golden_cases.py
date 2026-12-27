"""Canonical renderings of every prompt the Gradus-owned modules send.

Each entry is one model call with one typical parameter combination. The
fixtures under ``tests/fixtures/prompt_golden`` were generated from these
functions before the text moved into YAML; the golden test renders the same
case again and compares the bytes, so the move cannot change the text.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Callable

from deeptutor.services.rag.pipelines.library_search.concept_rounds import (
    ConceptRewriter,
    ConceptState,
)
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.discipline_filter import (
    build_classifier_prompt,
)
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    BookLabel,
    GivenDiscipline,
    LaneScope,
    RoundRecord,
    ScopeBoard,
    ScopeCatalog,
)
from deeptutor.services.rag.pipelines.library_search.intent import (
    ChunkType,
    RetrievalIntent,
)
from deeptutor.services.rag.pipelines.library_search.judge import (
    FigureJudgeRequestBuilder,
    JevJudge,
    TypeQuestionBuilder,
)
from deeptutor.services.rag.pipelines.library_search.lanes import (
    LaneFeedback,
    LaneQuery,
    LLMLaneQueryWriter,
    QueryFeedback,
)
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.query_expander import (
    ConceptDecomposer,
)


def _config() -> LibrarySearchConfig:
    return LibrarySearchConfig(jev_model="jev-fixture")


def _catalog() -> ScopeCatalog:
    return ScopeCatalog(
        {
            "book-a": BookLabel(main="math", fine="linear algebra", title="Linear Algebra"),
            "book-b": BookLabel(main="physics", fine="mechanics", title="Mechanics"),
            "book-c": BookLabel(main="cs", fine="algorithms", title="Algorithms"),
        }
    )


def _scope_board() -> ScopeBoard:
    board = ScopeBoard(
        _catalog(),
        {"learned_disciplines": ["physics", "cs"]},
    )
    previous = RoundRecord(1)
    previous.union = LaneScope(("math", "physics"), ("linear algebra",), "round one")
    previous.sufficient = False
    board.rounds.append(previous)
    board.best_lines = ["math/linear algebra relevance 2.5"]
    return board


def _intent() -> RetrievalIntent:
    return RetrievalIntent(
        intent_id="explain_definition",
        intent_text="Explain how eigenvalues are defined",
        required_types=(ChunkType.DEFINITION, ChunkType.THEOREM_STATEMENT),
    )


def _json_body(body: dict[str, Any]) -> str:
    return json.dumps(body, ensure_ascii=False, indent=2, sort_keys=False)


def library_search_cases() -> dict[str, str]:
    cases: dict[str, str] = {}
    writer = LLMLaneQueryWriter("en", _config(), None)

    cases["library_search_lane_query_plain"] = writer._prompt(
        QueryText("Explain eigenvalues and eigenvectors with an example"),
        round_no=1,
        used=[],
        feedback=None,
        limit=3,
    )
    cases["library_search_lane_query_scope_round2"] = writer._prompt(
        QueryText("特征值与特征向量的几何意义"),
        round_no=2,
        used=[LaneQuery("zh", "特征值 定义", frozenset({"llm"}), 1)],
        feedback=LaneFeedback(
            entries=(
                QueryFeedback("特征值 定义", 2, 1.5),
                QueryFeedback("特征向量", 0, None),
            )
        ),
        limit=2,
        intent=_intent(),
        scope_board=_scope_board(),
    )
    cases["library_search_scope_catalog"] = "\n".join(_catalog().prompt_lines())
    cases["library_search_scope_board_no_hint"] = "\n".join(ScopeBoard(_catalog()).prompt_lines(1))
    cases["library_search_scope_board_hint_round2"] = "\n".join(_scope_board().prompt_lines(2))
    for source in ("course", "jev", "keyword"):
        # A decided discipline; the writer only picks fine labels under the given main.
        cases[f"library_search_scope_board_given_{source}"] = "\n".join(
            ScopeBoard(
                _catalog(), given=GivenDiscipline.of({"main": "math", "source": source})
            ).prompt_lines(1)
        )
    cases["library_search_discipline_classifier"] = build_classifier_prompt(
        "Solve the differential equation of an RLC circuit",
        {"math": [], "physics": [], "medicine": []},
    )
    cases["library_search_concept_decomposer"] = ConceptDecomposer.prompt(
        "Compare compact and open sets, and explain their proofs",
        _intent(),
    )
    state = ConceptState("compact", "what is compact?")
    state.missing = [ChunkType.PROOF]
    state.queries[1] = ["compact set", "紧集"]
    cases["library_search_concept_rewriter"] = ConceptRewriter.prompt(
        "compare compact and open",
        [
            (
                state,
                [
                    {
                        "title": "Book",
                        "page": 3,
                        "types": ["definition"],
                        "score": 1.5,
                    }
                ],
            )
        ],
    )
    builder = TypeQuestionBuilder()
    cases["library_search_type_choice"] = _json_body(builder.build([1, 2]))
    cases["library_search_type_noul"] = _json_body(builder.build([1], scheme="noul"))
    cases["library_search_figure_questions"] = _json_body(FigureJudgeRequestBuilder.questions([1, 2]))
    jev = JevJudge(_config())
    cases["library_search_judge_candidates"] = _json_body(
        jev._candidate_body(
            "特征值与特征向量的几何意义",
            [
                "[书名：线性代数 | math/linear algebra] 定义：设 A 为 n 阶方阵……",
                "习题 3.2：求矩阵的特征值。",
            ],
            [True, False],
            _intent(),
        )
    )
    figures = FigureJudgeRequestBuilder.build(
        "图解特征向量的方向",
        [
            SimpleNamespace(
                visual_kind="figure",
                caption="图 3.1 特征向量的方向",
                page_context="特征向量在变换下保持方向。",
            ),
            SimpleNamespace(
                visual_kind="table",
                caption="",
                page_context="",
            ),
        ],
        None,
    )
    cases["library_search_figure_request"] = _json_body(
        {
            "state": figures[0][0],
            "questions": FigureJudgeRequestBuilder.questions(list(figures[0][1])),
        }
    )
    from deeptutor.services.rag.pipelines.library_search.web_fallback import (
        FallbackJevClient,
    )

    tree = FallbackJevClient(_config())
    cases["library_search_tree_web"] = _json_body(
        tree._web_body(
            query="特征值",
            intent=None,
            candidates=["特征值 - 维基百科 | zh.wikipedia.org | 特征值的定义与性质"],
        )
    )
    return cases


def _learning_question(
    prompt: str = "计算 ____ 的值。",
    expected_answer: str = "42",
    accepted_answers: list[str] | None = None,
):
    return SimpleNamespace(
        prompt=prompt,
        expected_answer=expected_answer,
        accepted_answers=accepted_answers or [],
    )


def learning_cases() -> dict[str, str]:
    cases: dict[str, str] = {}

    from deeptutor.learning import fill_blank_jev

    leaves = [
        _learning_question(),
        _learning_question("化简 ____。", "x+1", ["1+x"]),
    ]
    for label, batch in (("single", leaves[:1]), ("multi", leaves)):
        chunks = fill_blank_jev.route_chunks(batch)
        chunk_leaves, state = chunks[0]
        cases[f"learning_fill_blank_route_{label}"] = _json_body(
            {
                "model": "jev-fixture",
                "state": state,
                "questions": fill_blank_jev.route_questions_spec(len(chunk_leaves)),
            }
        )
    cases["learning_fill_blank_grade"] = _json_body(
        fill_blank_jev.grade_body(leaves[0], "42", ask_multi=True, model="jev-fixture") or {}
    )

    from deeptutor.learning.course_binding import CourseNamePrompt

    cases["learning_course_binding_system"] = CourseNamePrompt(
        limit=40, source="message"
    ).system_prompt()
    cases["learning_course_binding_message"] = CourseNamePrompt(limit=40, source="message").render(
        "需求价格弹性怎么算", []
    )
    cases["learning_course_binding_outline"] = CourseNamePrompt(limit=40, source="outline").render(
        "微观经济学：理解需求价格弹性",
        ["需求与供给", "弹性", "消费者行为"],
    )

    from deeptutor.learning.course_config import CourseMatchSettings
    from deeptutor.learning.course_matcher import JevCourseQuestions
    from deeptutor.learning.course_models import Course

    matcher = JevCourseQuestions(CourseMatchSettings())
    course = Course(
        course_id="c1",
        discipline="math",
        canonical_name="线性代数",
        aliases=["线代"],
        path_id="path-1",
        created_at=1.0,
        updated_at=2.0,
    )
    matcher_questions = matcher.course_questions([course])
    matcher_questions.update(matcher.discipline_question())
    cases["learning_course_matcher_request"] = _json_body(
        {
            "model": "jev-fixture",
            "state": matcher.state("线代里的特征值怎么算", [course]),
            "questions": matcher_questions,
        }
    )

    from deeptutor.learning.course_draft import CandidateMatcher

    draft_state = CandidateMatcher.jev_state()
    draft_questions = {
        "q1": {
            "type": "noul",
            "instructions": CandidateMatcher.book_question(
                "线性代数", "张三", "线性代数：理解特征值"
            ),
        },
        "q2": {
            "type": "noul",
            "instructions": CandidateMatcher.library_question("数学资料库", "线性代数：理解特征值"),
        },
    }
    cases["learning_course_draft_jev_request"] = _json_body(
        {"model": "jev-fixture", "state": draft_state, "questions": draft_questions}
    )

    from deeptutor.learning import outline_classifier
    from deeptutor.learning.models import (
        KnowledgePoint,
        KnowledgeType,
        LearningModule,
    )
    from deeptutor.learning.outline_classifier import OutlineClassifier

    module = LearningModule(
        id="m1",
        name="特征值",
        order=1,
        knowledge_points=[
            KnowledgePoint(
                id="kp1",
                name="特征值的定义",
                type=KnowledgeType.CONCEPT,
                module_id="m1",
            )
        ],
    )
    outline_capture: dict[str, str] = {}
    original_complete = outline_classifier.complete

    async def capture_outline(*, prompt: str, system_prompt: str) -> str:
        outline_capture["prompt"] = prompt
        outline_capture["system"] = system_prompt
        return '{"nodes":[{"id":"kp1","kind":"concept","weight":"normal"}]}'

    from deeptutor.services.llm.config import (
        LLMConfig,
        reset_scoped_llm_config,
        set_scoped_llm_config,
    )

    # Rendering needs no account: a model is already in effect, as in a turn.
    scope = set_scoped_llm_config(LLMConfig(model="golden", api_key=""))
    outline_classifier.complete = capture_outline
    try:
        import asyncio

        assert asyncio.run(OutlineClassifier().fill([module]))
    finally:
        outline_classifier.complete = original_complete
        reset_scoped_llm_config(scope)
    cases["learning_outline_classifier_system"] = outline_capture["system"]
    cases["learning_outline_classifier_user"] = outline_capture["prompt"]

    from deeptutor.learning import lesson_evidence, semantic_assessment

    class CapturedPrompt(Exception):
        pass

    async def capture_semantic(coro, module_name: str) -> str:
        original_request = semantic_assessment._request

        async def capture_request(config, instruction, payload, **kwargs):
            raise CapturedPrompt(instruction)

        semantic_assessment._request = capture_request
        try:
            await coro()
        except CapturedPrompt as exc:
            return str(exc)
        finally:
            semantic_assessment._request = original_request
        raise AssertionError(f"{module_name} did not build a prompt")

    judge_items = [
        {
            "question_id": "q1",
            "prompt": "计算 ____ 的值。",
            "expected_answer": "42",
            "answer": "42",
        }
    ]
    cases["learning_semantic_judge_plain"] = asyncio.run(
        capture_semantic(
            lambda: semantic_assessment.judge_answers(None, judge_items),
            "semantic judge",
        )
    )
    cases["learning_semantic_judge_reason"] = asyncio.run(
        capture_semantic(
            lambda: semantic_assessment.judge_answers(
                None, [{**judge_items[0], "fallback_reason": "not_fill_blank"}]
            ),
            "semantic judge with reason",
        )
    )

    async def bind_capture(count: int) -> str:
        original_route = semantic_assessment.route_questions
        original_validate = lesson_evidence.validate_evidence

        async def no_route(questions):
            return None

        def no_validate(*args, **kwargs):
            return None

        semantic_assessment.route_questions = no_route
        lesson_evidence.validate_evidence = no_validate
        try:
            questions = [
                SimpleNamespace(
                    question_id=f"q{index}",
                    knowledge_point_id="kp1",
                    module_id="m1",
                    provenance={},
                    source_evidence={},
                    prompt=f"问题 {index}",
                    question_type="short",
                    expected_answer="42",
                    explanation="",
                    accepted_answers=[],
                    choice_map={},
                )
                for index in range(1, count + 1)
            ]
            store = SimpleNamespace(list_interactions=lambda path_id: [])
            progress = SimpleNamespace(
                lesson_evidence={
                    "kp1": {
                        "sources": [
                            {
                                "ref": {
                                    "kb_ref": "kb",
                                    "document_key": "doc",
                                    "source_digest": "digest",
                                    "page_index": 0,
                                },
                                "text": "问题 1 的答案 42",
                                "quote": "答案 42",
                            }
                        ]
                    }
                },
                book_id="book-1",
                current_stage="review",
            )
            return await capture_semantic(
                lambda: semantic_assessment.bind_questions(store, progress, questions, None),
                "semantic bind",
            )
        finally:
            semantic_assessment.route_questions = original_route
            lesson_evidence.validate_evidence = original_validate

    cases["learning_semantic_bind_single"] = asyncio.run(bind_capture(1))
    cases["learning_semantic_bind_multi"] = asyncio.run(bind_capture(2))

    from deeptutor.learning.book_exercise import (
        BookExerciseConfig,
        BookExercisePicker,
        ChapterOption,
        ExerciseSource,
    )

    picker = BookExercisePicker(jev=lambda body: None)
    option = ChapterOption(
        source=ExerciseSource(
            source_id="source-1",
            kb_name="kb-1",
            document_key="doc-1",
            name="数学教材",
        ),
        chapter_key="ch1",
        title="第 1 章 一元二次方程",
        status="ok",
    )
    chapter_capture: dict[str, object] = {}

    async def capture_chapter(body):
        chapter_capture["body"] = body
        return {"answers": {"chapter1": {"choice": "c1"}}}

    picker._call_jev = capture_chapter
    asyncio.run(
        picker._choose_chapter(
            [option],
            name="一元二次方程",
            goal="掌握求根公式",
            chapter="第 1 章",
        )
    )
    cases["learning_book_exercise_chapter_choice"] = _json_body(chapter_capture["body"])
    anchors = BookExerciseConfig.difficulty_anchors()
    cases["learning_book_exercise_difficulty_anchors"] = "\n".join(anchors)

    from deeptutor.learning.exercise_index import (
        AnswerRegion,
        BlockCandidates,
        BookLine,
        BookSection,
        BookText,
        BuildInputs,
        CandidatePage,
        ChapterDifficulty,
        ChapterRun,
        ExtractedProblem,
        IndexChapter,
        RuleAuthor,
        RuleSample,
    )

    questions_book = BookText(
        document_key="questions",
        fingerprint="fp-questions",
        sections=(BookSection(title="第 1 章 数与式", start_page=0, end_page=0),),
        pages={0: (BookLine(0, "p0", "1. 计算 2+2"), BookLine(0, "p0", "2. 化简 x+x"))},
    )
    answers_book = BookText(
        document_key="answers",
        fingerprint="fp-answers",
        pages={1: (BookLine(1, "p1", "1. 4"), BookLine(1, "p1", "2. 2x"))},
    )
    chapter = IndexChapter(
        key="ch1",
        title="第 1 章 数与式",
        ordinal=0,
        start_page=0,
        end_page=0,
        number=1,
        label="1",
    )
    candidates = BlockCandidates(
        tree_titles=("第 1 章 数与式",),
        recurring=("习题",),
        pages=(
            CandidatePage(
                page_index=0,
                chapter_key="ch1",
                density=0.5,
                numbered=4,
                signals=("dense", "recurring"),
            ),
        ),
    )
    inputs = BuildInputs(
        book=questions_book,
        chapters=[chapter],
        answers=AnswerRegion(book=answers_book, spans=((1, 1),)),
        candidates=candidates,
        needs_answers=True,
    )
    sample = RuleSample(chapters=(chapter,), question_pages=(0,), answer_pages=(1,))
    author = RuleAuthor(writer=SimpleNamespace())
    cases["learning_exercise_index_system_answers"] = author._system(inputs)
    cases["learning_exercise_index_system_no_answers"] = author._system(
        BuildInputs(
            book=questions_book,
            chapters=[chapter],
            answers=AnswerRegion(book=None),
            candidates=candidates,
            needs_answers=False,
        )
    )
    cases["learning_exercise_index_opening"] = author._opening(inputs, sample)
    cases["learning_exercise_index_render_questions"] = author._render(
        questions_book, (0, 2), label="questions"
    )
    cases["learning_exercise_index_render_answers"] = author._render(
        answers_book, (1,), label="answers"
    )
    duplicate_run = ChapterRun(
        chapter=chapter,
        issues=[
            {"issue": "duplicate_number", "number": "1"},
            {"issue": "duplicate_number", "number": "2"},
        ],
    )
    cases["learning_exercise_index_hints"] = "\n".join(author._hints([duplicate_run], inputs))

    problems = [
        ExtractedProblem(
            number="1",
            ordinal=1,
            block=0,
            page_start=0,
            page_end=0,
            chunk_ids=["p0"],
            lines=["计算 2+2"],
        ),
        ExtractedProblem(
            number="2",
            ordinal=2,
            block=0,
            page_start=0,
            page_end=0,
            chunk_ids=["p0"],
            lines=["化简 x+x"],
        ),
    ]
    difficulty_capture: dict[str, object] = {}
    original_call = fill_blank_jev.call

    async def capture_difficulty(client, body):
        difficulty_capture["body"] = body
        return {"answers": {}}

    fill_blank_jev.call = capture_difficulty
    try:
        difficulty = ChapterDifficulty(lambda body: None, model="jev-fixture")
        asyncio.run(difficulty._ask(problems, title="第 1 章 数与式"))
    finally:
        fill_blank_jev.call = original_call
    cases["learning_exercise_index_difficulty"] = _json_body(difficulty_capture["body"])

    return cases


CASES: dict[str, Callable[[], str]] = {
    "library_search": library_search_cases,
    "learning": learning_cases,
}


def all_cases() -> dict[str, str]:
    out: dict[str, str] = {}
    for factory in CASES.values():
        out.update(factory())
    return out
