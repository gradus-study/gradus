# Modified by the Gradus project, 2026.
"""Semantic decisions are bounded, fenced, and never manufactured from a failure."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import pytest

from deeptutor.learning.models import InteractionStatus
from deeptutor.learning.service import MasteryInteractionError
from tests._support.library_seed import seed_library
from tests.capabilities.test_mastery_question_groups import group, leaf

pytest_plugins = ["tests.capabilities.test_mastery_question_groups"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            {"supported": False, "citations": [{"index": 0, "quote": "alpha and beta"}]},
            "The selected source does not support this exact question and answer key.",
        ),
        (
            {"supported": True, "citations": []},
            "The selected source does not support this exact question and answer key.",
        ),
        (
            {"supported": True, "citations": [{"index": 0, "quote": "<table> \n\t </table>"}]},
            "Question support quote is absent from the source.",
        ),
    ],
    ids=["unsupported", "missing-citations", "normalized-empty-citation"],
)
async def test_source_binding_refuses_unusable_model_support(service, monkeypatch, reply, message):
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = _source_packet("alpha and beta")
    prepare_sources(service, progress)

    async def support(*args, **kwargs):
        return reply

    model_reply(monkeypatch, support=support)
    question = leaf()
    with pytest.raises(semantic.AssessmentUnavailable) as error:
        await semantic.bind_question(service.store, progress, question)
    assert str(error.value) == message
    assert "assessment_contract" not in question.source_evidence


@pytest.mark.asyncio
@pytest.mark.parametrize("reply_id", ["q1", "other-question"], ids=["matching-id", "wrong-id"])
async def test_semantic_judgment_requires_the_requested_question_id(service, monkeypatch, reply_id):
    from deeptutor.learning import semantic_assessment as semantic
    from deeptutor.services.llm import factory

    async def complete(**kwargs):
        items = json.loads(kwargs["messages"][1]["content"])
        assert items[0]["question_id"] == "q1"
        return json.dumps(
            {
                "verdicts": [
                    {
                        "question_id": reply_id,
                        "result": "correct",
                        "confidence": 0.99,
                        "feedback": "Synthetic feedback",
                    }
                ]
            }
        )

    monkeypatch.setattr(factory, "complete_with_config", complete)
    question = leaf()
    items = [
        {
            **semantic.question_contract(question),
            "answer": "Synthetic answer",
            "source_evidence": {},
        }
    ]
    if reply_id == "q1":
        result = await semantic.judge_answers(None, items)
        assert {key: value.model_dump() for key, value in result.items()} == {
            "q1": {
                "result": "correct",
                "confidence": 0.99,
                "feedback": "Synthetic feedback",
                "judge": None,
            }
        }
    else:
        with pytest.raises(semantic.AssessmentUnavailable) as error:
            await semantic.judge_answers(None, items)
        assert str(error.value) == "Invalid assessment response; retry. No grade was saved."


def model_reply(monkeypatch, *, judge=None, support=None):
    """Return provider JSON while exercising source authorization and response parsing."""
    from deeptutor.services.llm import factory

    previous = factory.complete_with_config
    judge = judge or getattr(previous, "judge", None)
    support = support or getattr(previous, "support", None)

    async def complete(**kwargs):
        messages = kwargs["messages"]
        payload = json.loads(messages[1]["content"])
        if isinstance(payload, list):
            verdicts = await judge(kwargs["config"], payload)
            response = {
                "verdicts": [
                    {"question_id": question_id, **verdict.model_dump(exclude={"judge"})}
                    for question_id, verdict in verdicts.items()
                ]
            }
        else:
            response = await support(kwargs["config"], messages[0]["content"], payload)
        return json.dumps(response)

    complete.judge = judge
    complete.support = support
    monkeypatch.setattr(factory, "complete_with_config", complete)


def model_judge(monkeypatch, answer):
    model_reply(monkeypatch, judge=answer)


@pytest.fixture(autouse=True)
def source_library(casdoor_kbs, library_search):
    global SOURCE_LABEL
    SOURCE_LABEL = library_search.fresh_label()
    casdoor_kbs("test-kb")


SOURCE_LABEL = ""


def prepare_sources(service, progress):
    """Publish a synthetic PDF and real searchable page catalog for saved packets."""
    from deeptutor.access.knowledge import resolve_for_rag
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning.models import TopicMetadata, TopicSource, TopicSourceKind
    from deeptutor.services.rag.source_pages import SourceRef, parse_artifacts_dir, source_digest
    from tests._support.pdf_fixtures import PDFBuilder

    resource = resolve_for_rag("test-kb")
    directory = Path(resource.base_dir) / resource.name
    raw = directory / "raw"
    raw.mkdir(exist_ok=True)
    pdf_path = raw / "lesson.pdf"
    pdf = PDFBuilder()
    pdf.add_page().text((20, 30), "Synthetic alpha and beta evidence.")
    pdf.write(pdf_path)
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(
            seed_library,
            directory,
            SOURCE_LABEL,
            {"lesson.pdf": "Synthetic alpha and beta evidence."},
        ).result()
    pdf.write(pdf_path)
    metadata_path = directory / "metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["rag_provider"] = "library_search"
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    ref = SourceRef(
        kb_ref="test-kb",
        document_key="lesson.pdf",
        source_digest=source_digest(pdf_path),
        page_index=0,
    ).model_dump()
    artifacts = parse_artifacts_dir(directory)
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "source_pages.json").write_text(json.dumps({"schema_version": 1, "pages": [ref]}))
    service.store.put_topic(
        TopicMetadata(path_id="p"),
        [
            TopicSource(
                id="s",
                kind=TopicSourceKind.FILE,
                label="Synthetic lesson",
                source_id="lesson.pdf",
                metadata={"kb_name": "test-kb", "path": "lesson.pdf"},
            )
        ],
    )
    progress.lesson_evidence = json.loads(json.dumps(progress.lesson_evidence))
    for kp_id, packet in progress.lesson_evidence.items():
        packet.update(
            schema_version=1,
            status="ready",
            objective_fingerprint=lesson_evidence.objective_fingerprint(progress, kp_id),
            scope_fingerprint=lesson_evidence.scope_snapshot(
                service.store.get_topic("p"), progress, kp_id
            )[0],
        )
        for source in packet["sources"]:
            source["ref"] = ref
    progress.version = service.store.load("p").version
    service.save(progress)


@pytest.mark.parametrize("grouped", [False, True])
def test_loop_seed_preserves_partial_and_clarification_receipts(grouped):
    from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
    from deeptutor.core.context import UnifiedContext

    receipt = {
        "question_id": "q1",
        "result": "partial",
        "is_correct": None,
        "final": True,
        "feedback": "One relationship is missing.",
    }
    context = UnifiedContext(user_message="my reply")
    context.metadata["mastery_card_grade"] = {
        "is_correct": None,
        "result": {"results": [receipt], "complete": True} if grouped else receipt,
    }
    seed = MasteryLoopCapability()._grade_seed(context)
    assert "partial" in seed and "One relationship is missing." in seed
    receipt.update(result="ungraded", final=False, needs_clarification=True)
    if grouped:
        context.metadata["mastery_card_grade"]["result"].update(
            complete=False, remaining_question_ids=["q1"]
        )
    seed = MasteryLoopCapability()._grade_seed(context)
    assert "ungraded" in seed and "clarif" in seed
    assert "incorrect" not in seed
    assert "correct option" not in seed and "pose the next question" not in seed


@pytest.mark.asyncio
async def test_corrected_key_does_not_inherit_old_aliases(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    question = leaf(expected="alpha")
    question.accepted_answers = ["alpha", "first letter"]
    service.register_question("p", question)

    async def first_judge(config, items):
        # An alias is no longer an exact shortcut; the stub judge accepts it.
        assert items[0]["answer"] == "first letter"
        return {"q1": semantic.Verdict(result="correct", confidence=0.99, feedback="Alias.")}

    model_judge(monkeypatch, first_judge)
    await service.grade_interaction_semantic("p", answer="first letter", question_id="q1")

    async def judge(config, items):
        assert items[0]["expected_answer"] == "beta"
        assert items[0]["accepted_answers"] == []
        return {
            "q1": semantic.Verdict(
                result="incorrect",
                confidence=0.99,
                feedback="The corrected question asks for beta.",
            )
        }

    model_judge(monkeypatch, judge)
    progress, receipt = await service.repair_question_semantic(
        "p", "q1", action="correct", expected_answer="beta", reason="Corrected the mistaken key."
    )
    assert receipt["is_correct"] is False
    assert progress.quiz_attempts[0].result == "incorrect"


@pytest.mark.asyncio
async def test_challenged_group_grade_reassesses_saved_answer_and_repairs_all_receipts(
    service, monkeypatch
):
    from deeptutor.learning import semantic_assessment as semantic

    service.register_question("p", group())

    # This stub wrongly rejects a correct explanation. Both
    # short leaves reach the judge.
    async def historical_judge(config, items):
        verdicts = {"q1": "incorrect", "q2": "correct"}
        return {
            item["question_id"]: semantic.Verdict(
                result=verdicts[item["question_id"]], confidence=0.99, feedback="Historical."
            )
            for item in items
        }

    model_judge(monkeypatch, historical_judge)
    await service.grade_interaction_semantic(
        "p",
        answer="",
        question_id="g",
        answers={"q1": "The first Greek letter is alpha.", "q2": "beta"},
    )

    async def judge(config, items):
        assert items[0]["answer"] == "The first Greek letter is alpha."
        return {
            "q1": semantic.Verdict(
                result="correct", confidence=0.99, feedback="The longer explanation is equivalent."
            )
        }

    model_judge(monkeypatch, judge)
    progress, receipt = await service.repair_question_semantic(
        "p",
        "q1",
        action="correct",
        expected_answer="alpha",
        reason="The learner challenged the lexical rejection.",
    )
    assert receipt["is_correct"] is True and receipt["result"] == "correct"
    assert progress.quiz_attempts[0].result == "correct"
    assert progress.learning_evidence[0].result == "correct"
    parent = service.store.get_interaction("p", "g")
    assert parent.result["result"] == "correct"
    assert parent.result["results"][0]["feedback"] == "The longer explanation is equivalent."
    assert len(progress.quiz_attempts) == 2


@pytest.mark.asyncio
async def test_paraphrase_is_semantic_and_replay_is_free(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    calls = []

    async def judge(config, items):
        calls.append(items)
        return {
            item["question_id"]: semantic.Verdict(
                result="correct", confidence=0.96, feedback="Same meaning."
            )
            for item in items
        }

    model_judge(monkeypatch, judge)
    service.register_question("p", leaf(expected="photosynthesis"))
    progress, interaction, _ = await service.grade_interaction_semantic(
        "p", answer="Plants turn sunlight into stored chemical energy.", question_id="q1"
    )
    assert interaction.result["is_correct"] is True
    assert progress.quiz_attempts[0].user_answer.startswith("Plants")
    await service.grade_interaction_semantic("p", answer="anything", question_id="q1")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_uncertain_group_keeps_only_unfinished_leaf_revisable(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    async def judge(config, items):
        # Verbatim keys reach the judge too; the stub accepts them and is
        # uncertain about everything else.
        return {
            item["question_id"]: semantic.Verdict(
                result="correct", confidence=0.99, feedback="Matches the key."
            )
            if item["answer"] == item["expected_answer"]
            else semantic.Verdict(
                result="ungraded", confidence=0.4, feedback="Explain the mechanism."
            )
            for item in items
        }

    model_judge(monkeypatch, judge)
    service.register_question("p", group())
    progress, interaction, _ = await service.grade_interaction_semantic(
        "p", answer="", question_id="g", answers={"q1": "alpha", "q2": "maybe"}
    )
    assert interaction.result["remaining_question_ids"] == ["q2"]
    assert len(progress.quiz_attempts) == 1
    assert service.store.get_interaction("p", "q2").status == InteractionStatus.GRADED
    service.record_question_answer("p", "", interaction_id="g", answers={"q2": "beta"})
    progress, interaction, _ = await service.grade_interaction_semantic(
        "p", answer="", question_id="g"
    )
    assert interaction.result["complete"]
    assert len(progress.quiz_attempts) == 2
    with pytest.raises(MasteryInteractionError):
        service.record_question_answer("p", "", interaction_id="g", answers={"q1": "changed"})


@pytest.mark.asyncio
async def test_provider_failure_does_not_save_wrong_answer(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    async def judge(config, items):
        raise semantic.AssessmentUnavailable("Retry connection")

    model_judge(monkeypatch, judge)
    service.register_question("p", leaf())
    with pytest.raises(MasteryInteractionError, match="Retry"):
        await service.grade_interaction_semantic("p", answer="a paraphrase", question_id="q1")
    assert not service.store.load("p").quiz_attempts


@pytest.mark.asyncio
async def test_partial_has_own_evidence_without_error_record(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    async def judge(config, items):
        return {
            item["question_id"]: semantic.Verdict(
                result="partial", confidence=0.95, feedback="Missing the second part."
            )
            for item in items
        }

    model_judge(monkeypatch, judge)
    service.register_question("p", leaf())
    progress, interaction, _ = await service.grade_interaction_semantic(
        "p", answer="some of it", question_id="q1"
    )
    assert interaction.result["result"] == "partial"
    assert interaction.result["is_correct"] is None
    assert progress.quiz_attempts[0].result == "partial"
    assert progress.learning_evidence[0].result == "partial"
    # A partial (s = 0.5) level-3 answer moves θ from 1000 to 1024.94.
    assert progress.mastery_theta["kp1"] == pytest.approx(1024.935704958204)
    assert progress.mastery_levels["kp1"] == pytest.approx(0.29991427327760545)
    assert not progress.error_records


@pytest.mark.asyncio
async def test_changed_contract_while_judging_cannot_commit(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    async def judge(config, items):
        def change(tx):
            row = tx.get_interaction("q1")
            row.question.expected_answer = "different key"
            tx.put_interaction(row)

        service.store.mutate("p", change)
        return {"q1": semantic.Verdict(result="correct", confidence=0.95, feedback="Matches")}

    model_judge(monkeypatch, judge)
    service.register_question("p", leaf())
    with pytest.raises(MasteryInteractionError, match="changed"):
        await service.grade_interaction_semantic("p", answer="paraphrase", question_id="q1")
    assert not service.store.load("p").quiz_attempts


@pytest.mark.asyncio
async def test_permission_rechecked_after_judgment(service, monkeypatch):
    from deeptutor.access.knowledge import resolve_for_rag
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = _source_packet("alpha is the first letter")
    prepare_sources(service, progress)
    resource = resolve_for_rag("test-kb")

    async def judge(config, items):
        # Removing the selected PDF makes the real post-model source check fail.
        path = Path(resource.base_dir) / resource.name / "raw" / "lesson.pdf"
        path.rename(path.with_suffix(".unavailable"))
        return {"q1": semantic.Verdict(result="correct", confidence=0.95, feedback="Matches")}

    async def support(*args, **kwargs):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha is the first letter"}],
        }

    model_reply(monkeypatch, support=support)
    model_judge(monkeypatch, judge)
    service.register_question("p", leaf())
    with pytest.raises(MasteryInteractionError, match="access"):
        await service.grade_interaction_semantic("p", answer="paraphrase", question_id="q1")
    assert not service.store.load("p").quiz_attempts


@pytest.mark.asyncio
async def test_single_uncertain_answer_revises_without_reopening_lifecycle(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    async def judge(config, items):
        # The verbatim key is judged too; the stub is confident only about it.
        confidence = 0.99 if items[0]["answer"] == items[0]["expected_answer"] else 0.3
        return {
            "q1": semantic.Verdict(
                result="correct", confidence=confidence, feedback="Please clarify."
            )
        }

    model_judge(monkeypatch, judge)
    service.register_question("p", leaf())
    service.record_question_answer("p", "unclear", interaction_id="q1")
    progress, row, _ = await service.grade_interaction_semantic(
        "p", answer="invented", question_id="q1"
    )
    assert row.status == InteractionStatus.ANSWERED
    assert row.user_answer == "unclear"
    assert not progress.quiz_attempts
    service.record_question_answer("p", "alpha", interaction_id="q1")
    progress, row, _ = await service.grade_interaction_semantic(
        "p", answer="ignored", question_id="q1"
    )
    assert row.result["final"] and row.result["is_correct"] is True
    assert len(progress.quiz_attempts) == 1


@pytest.mark.asyncio
async def test_negation_is_not_a_lexical_fast_pass(service, monkeypatch):
    from deeptutor.learning import semantic_assessment as semantic

    async def judge(config, items):
        assert items[0]["answer"] == "not alpha"
        return {
            "q1": semantic.Verdict(
                result="incorrect", confidence=0.98, feedback="The negation contradicts the key."
            )
        }

    model_judge(monkeypatch, judge)
    service.register_question("p", leaf())
    progress, row, _ = await service.grade_interaction_semantic(
        "p", answer="not alpha", question_id="q1"
    )
    assert row.result["result"] == "incorrect"
    assert row.result["is_correct"] is False
    assert len(progress.error_records) == 1


@pytest.mark.asyncio
async def test_partial_packet_binds_only_exact_question_and_rejects_forged_original(
    service, monkeypatch
):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = {
        "coverage": {"scope": "focus", "complete": False},
        "sources": [
            {
                "ref": {},
                "text": "alpha is the first letter",
                "quote": "alpha",
                "supports": "letter order",
            }
        ],
    }
    prepare_sources(service, progress)

    async def request(*args, **kwargs):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha is the first letter"}],
            "provenance": "original",
        }

    model_reply(monkeypatch, support=request)
    question = leaf()
    await semantic.bind_question(service.store, progress, question)
    assert question.source_evidence["assessment_contract"]["provenance"] == "adapted"
    semantic.validate_question(service.store, progress, question)
    question.expected_answer = "beta"
    with pytest.raises(lesson_evidence.LessonUnavailable, match="changed"):
        semantic.validate_question(service.store, progress, question)


@pytest.mark.asyncio
async def test_question_support_must_quote_real_evidence(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = {"sources": [{"ref": {}, "text": "unrelated material"}]}
    prepare_sources(service, progress)

    async def request(*args, **kwargs):
        return {"supported": True, "citations": [{"index": 0, "quote": "fabricated fact"}]}

    model_reply(monkeypatch, support=request)
    with pytest.raises(semantic.AssessmentUnavailable, match="absent"):
        await semantic.bind_question(service.store, progress, leaf())


def _source_packet(*texts):
    return {"sources": [{"ref": {}, "text": text} for text in texts]}


@pytest.mark.asyncio
async def test_restated_correct_question_is_refused_without_spending_a_request(
    service, monkeypatch
):
    """A question already answered correctly must not be re-registered.

    When novel questions fail source verification the tutor falls back on the
    one item that always binds and re-poses what the learner already got right.
    That is not fresh evidence, so ``bind_questions`` refuses the restatement
    before the bounded source request is even attempted.
    """
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = _source_packet("alpha is the first letter")
    prepare_sources(service, progress)
    prior = leaf(expected="alpha")
    prior.source_evidence = progress.lesson_evidence["kp1"]
    service.register_question("p", prior)

    # The short answer is graded by the semantic judge (stubbed offline),
    # after the usual bounded source check (stubbed to support the key).
    async def support(*args, **kwargs):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha is the first letter"}],
        }

    async def judge(config, items):
        return {"q1": semantic.Verdict(result="correct", confidence=0.99, feedback="Correct.")}

    model_reply(monkeypatch, support=support)
    model_judge(monkeypatch, judge)
    await service.grade_interaction_semantic("p", answer="alpha", question_id="q1")
    assert service.store.load("p").quiz_attempts[0].is_correct

    calls = []

    async def request(*args, **kwargs):
        calls.append(args)
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha is the first letter"}],
        }

    model_reply(monkeypatch, support=request)
    restated = leaf("q2")
    restated.prompt = prior.prompt  # Exact source-backed exercise, not a fuzzy match.
    with pytest.raises(semantic.AssessmentUnavailable, match="already answered correctly"):
        await semantic.bind_question(service.store, progress, restated)
    assert not calls


@pytest.mark.asyncio
async def test_distinct_question_on_the_same_objective_is_not_refused(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = _source_packet("alpha and beta are letters")
    prepare_sources(service, progress)
    service.register_question("p", leaf(expected="alpha"))
    service.grade_interaction("p", answer="alpha", question_id="q1")

    async def request(*args, **kwargs):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha and beta are letters"}],
        }

    model_reply(monkeypatch, support=request)
    distinct = leaf("q2", expected="beta")
    distinct.prompt = "How many distinct letters follow the open relationship?"
    await semantic.bind_question(service.store, progress, distinct)
    assert distinct.source_evidence["assessment_contract"]["provenance"] == "adapted"


@pytest.mark.asyncio
async def test_same_answer_key_with_a_different_stem_is_not_refused(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = _source_packet("alpha is the first letter")
    prepare_sources(service, progress)
    service.register_question("p", leaf(expected="alpha"))
    service.grade_interaction("p", answer="alpha", question_id="q1")

    async def request(*args, **kwargs):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha is the first letter"}],
        }

    model_reply(monkeypatch, support=request)
    same_key = leaf("q2", expected="alpha")
    same_key.prompt = "How many moons does Jupiter have?"
    await semantic.bind_question(service.store, progress, same_key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_text, quote",
    [
        # A PDF line wrap and indentation split the parsed words.
        (
            "…看出如何組織、表達與連結數學想\n   法；…",
            "…看出如何組織、表達與連結數學想法；…",
        ),
        # HTML table markup is present only in the parsed text.
        (
            "<tr><td>alpha</td><td>is</td></tr> the first letter",
            "alpha is the first letter",
        ),
        # Full-width parentheses in the parsed text vs. half-width in the quote.
        (
            "The set （alpha, beta） is ordered",
            "The set (alpha, beta) is ordered",
        ),
    ],
)
async def test_faithful_citation_tolerates_formatting_only_differences(
    service, monkeypatch, source_text, quote
):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = {"sources": [{"ref": {}, "text": source_text}]}
    prepare_sources(service, progress)

    async def request(*args, **kwargs):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": quote}],
            "provenance": "adapted",
        }

    model_reply(monkeypatch, support=request)
    question = leaf()
    await semantic.bind_question(service.store, progress, question)
    assert question.source_evidence["assessment_contract"]["citations"] == [
        {"index": 0, "quote": quote}
    ]


@pytest.mark.asyncio
async def test_whitespace_only_quote_still_rejected_after_normalization(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = {"sources": [{"ref": {}, "text": "alpha and beta"}]}
    prepare_sources(service, progress)

    async def request(*args, **kwargs):
        return {"supported": True, "citations": [{"index": 0, "quote": " \n\t*_`| "}]}

    model_reply(monkeypatch, support=request)
    with pytest.raises(semantic.AssessmentUnavailable, match="absent"):
        await semantic.bind_question(service.store, progress, leaf())


@pytest.mark.asyncio
async def test_group_source_binding_is_one_call_with_individual_contracts(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    packet = {"sources": [{"ref": {}, "text": "alpha and beta are letters"}]}
    progress.lesson_evidence = {"kp1": packet, "kp2": packet}
    prepare_sources(service, progress)
    calls = []

    async def request(config, instruction, payload, **kwargs):
        calls.append(payload)
        return {
            "contracts": [
                {
                    "question_id": item["question"]["question_id"],
                    "supported": True,
                    "citations": [{"index": 0, "quote": "alpha and beta are letters"}],
                    "provenance": "adapted",
                }
                for item in payload["questions"]
            ]
        }

    model_reply(monkeypatch, support=request)
    question = group()
    await semantic.bind_questions(service.store, progress, question.questions)
    assert len(calls) == 1
    assert (
        question.questions[0].source_evidence["assessment_contract"]["fingerprint"]
        != question.questions[1].source_evidence["assessment_contract"]["fingerprint"]
    )


@pytest.mark.asyncio
async def test_source_assessment_sends_pixels_with_no_silent_fallback(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic
    from deeptutor.services.llm import factory

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = _source_packet("Synthetic visual relationship.")
    prepare_sources(service, progress)
    source = progress.lesson_evidence["kp1"]["sources"][0]
    image = lesson_evidence.image_message([source])
    expected_images = [part for part in image["content"] if part["type"] == "image_url"]
    assert len(expected_images) == 1
    assert expected_images[0]["image_url"]["url"].startswith("data:image/")

    async def complete(**kwargs):
        assert kwargs["allow_image_fallback"] is False
        assert kwargs["messages"][-1]["role"] == "user"
        assert [
            part for part in kwargs["messages"][-1]["content"] if part["type"] == "image_url"
        ] == expected_images
        return '{"verdicts":[{"question_id":"q","result":"correct","confidence":0.99,"feedback":"The visual relationship matches."}]}'

    monkeypatch.setattr(factory, "complete_with_config", complete)
    result = await semantic.judge_answers(
        object(), [{"question_id": "q", "source_evidence": {"sources": [source]}}]
    )
    assert result["q"].result == "correct"


def focused_packet():
    return {
        "id": "scoped-source",
        "coverage": {"scope": "focus", "complete": False},
        "sources": [
            {
                "ref": {},
                "text": "alpha and beta are letters",
                "quote": "alpha and beta",
                "supports": "letter names",
            }
        ],
    }


async def focused_support(*args, **kwargs):
    return {
        "supported": True,
        "citations": [{"index": 0, "quote": "alpha and beta are letters"}],
        "provenance": "adapted",
    }


@pytest.mark.asyncio
async def test_scoped_group_clarification_resume_and_exactly_once_credit(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic
    from deeptutor.learning.pending import public_pending_question

    model_reply(monkeypatch, support=focused_support)
    progress = service.store.load("p")
    progress.lesson_evidence = {"kp1": focused_packet(), "kp2": focused_packet()}
    prepare_sources(service, progress)
    with pytest.raises(lesson_evidence.LessonUnavailable, match="teaching slice"):
        lesson_evidence.validate_evidence(
            service.store, progress, "kp1", progress.lesson_evidence["kp1"]
        )
    question = group()
    for child in question.questions:
        await semantic.bind_question(service.store, progress, child)
    service.register_question("p", question)
    assert "assessment_contract" not in str(public_pending_question(question).to_dict())
    calls = []

    async def judge(config, items):
        calls.append(items)
        # Verbatim keys reach the judge too; the stub accepts them and is
        # uncertain about "maybe".
        return {
            item["question_id"]: semantic.Verdict(
                result="correct", confidence=0.99, feedback="Matches the key."
            )
            if item["answer"] == item["expected_answer"]
            else semantic.Verdict(
                result="ungraded", confidence=0.4, feedback="Please clarify the second letter."
            )
            for item in items
        }

    model_judge(monkeypatch, judge)
    service.record_question_answer(
        "p", "", interaction_id="g", answers={"q1": "alpha", "q2": "maybe"}
    )
    progress, interaction, _ = await service.grade_interaction_semantic(
        "p", answer="", question_id="g"
    )
    assert interaction.status == InteractionStatus.ANSWERED
    assert interaction.result["remaining_question_ids"] == ["q2"]
    service.register_question("p", None, pending_action="resume", resume_question_id="g")
    service.record_question_answer("p", "", interaction_id="g", answers={"q2": "beta"})
    progress, interaction, _ = await service.grade_interaction_semantic(
        "p", answer="", question_id="g"
    )
    assert interaction.result["complete"]
    assert [attempt.question_id for attempt in progress.quiz_attempts] == ["q1", "q2"]
    replay, _, replayed = await service.grade_interaction_semantic("p", answer="", question_id="g")
    # One judge call per submission (the resumed "beta" is judged too); the
    # replay adds none.
    assert replayed and len(replay.learning_evidence) == 2 and len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "source_text, quote",
    [
        ("x_1", "x1"),
        ("a*b", "ab"),
        ("x < 0 and y > 1", "x1"),
        ("x₂", "x2"),
        ("x²", "x2"),
        ("not able", "notable"),
        ("|x|", "||"),
    ],
)
async def test_citation_normalization_does_not_accept_changed_math_or_words(
    service, monkeypatch, source_text, quote
):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.lesson_evidence["kp1"] = {"sources": [{"ref": {}, "text": source_text}]}
    prepare_sources(service, progress)

    async def request(*args, **kwargs):
        return {"supported": True, "citations": [{"index": 0, "quote": quote}]}

    model_reply(monkeypatch, support=request)
    with pytest.raises(semantic.AssessmentUnavailable, match="absent"):
        await semantic.bind_question(service.store, progress, leaf())


def test_same_answer_does_not_make_different_math_a_duplicate():
    from deeptutor.learning import semantic_assessment as semantic

    prior = leaf(expected="4")
    prior.prompt = "What is 2+2?"
    prior.source_evidence = _source_packet("Exercise sheet")
    candidate = prior.model_copy(deep=True)
    candidate.prompt = "What is 2*2?"
    semantic._refuse_restatement(candidate, [prior])


def test_repeated_prompt_on_another_objective_or_source_is_allowed():
    from deeptutor.learning import semantic_assessment as semantic

    prior = leaf(expected="4")
    prior.source_evidence = _source_packet("First exercise")
    candidate = prior.model_copy(deep=True)
    candidate.knowledge_point_id = "another-objective"
    semantic._refuse_restatement(candidate, [prior])
    candidate.knowledge_point_id = prior.knowledge_point_id
    candidate.source_evidence = _source_packet("Another exercise")
    semantic._refuse_restatement(candidate, [prior])


@pytest.mark.asyncio
async def test_review_stage_can_repeat_an_answered_question(service, monkeypatch):
    from deeptutor.learning import lesson_evidence
    from deeptutor.learning import semantic_assessment as semantic

    progress = service.store.load("p")
    progress.current_stage = "review"
    progress.lesson_evidence["kp1"] = _source_packet("alpha is the first letter")
    prepare_sources(service, progress)
    prior = leaf(expected="alpha")
    prior.source_evidence = progress.lesson_evidence["kp1"]
    service.register_question("p", prior)
    service.grade_interaction("p", answer="alpha", question_id="q1")

    async def support(*a, **kw):
        return {
            "supported": True,
            "citations": [{"index": 0, "quote": "alpha is the first letter"}],
        }

    model_reply(monkeypatch, support=support)
    await semantic.bind_question(service.store, progress, leaf("review", expected="alpha"))
