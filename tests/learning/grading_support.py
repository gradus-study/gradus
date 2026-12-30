# MIT-licensed project file (not derived from DeepTutor sources).
"""Questions, a learning path and scripted models for the tests of grading and re-grading.

Learning records and conversations are the account's real databases. Only the two models are
scripted: JEV as the client the grader is given, the semantic judge as its provider's HTTP server.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from openai import AsyncOpenAI

from deeptutor.learning.grader import Grader
from deeptutor.learning.lesson_evidence import objective_fingerprint
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
    LearningProgress,
    PendingOption,
    PendingQuestion,
    TopicMetadata,
    TopicSource,
)
from deeptutor.learning.semantic_assessment import fingerprint
from deeptutor.learning.service import LearningService

#: A legacy card kept these labels only; the turn that posed it still has the texts.
CITIES = {"A": "London", "B": "Paris", "C": "Rome"}
CAPITAL_PROMPT = "Which city is the capital of France?"


class ScriptedJev:
    """A JEV client that gives the next response, or raises it when it is an exception."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def __call__(self, body: dict) -> dict:
        self.calls.append(body)
        if not self.responses:
            raise AssertionError("unexpected JEV call")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class JudgeModel:
    """The provider behind the semantic judge: gives the next scripted text, keeps every request."""

    def __init__(self) -> None:
        self.answers: list[str] = []
        self.requests: list[dict[str, Any]] = []

    def will_say(self, question_id: str, result: str, feedback: str) -> None:
        verdict = {"result": result, "confidence": 0.99, "feedback": feedback}
        self.answers.append(json.dumps({"verdicts": [{"question_id": question_id, **verdict}]}))

    def asked(self) -> list[list[dict[str, Any]]]:
        """The questions and answers of each request."""
        return [json.loads(request["messages"][-1]["content"]) for request in self.requests]

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        # A request nobody expected gets no verdict; the test then fails on ``requests``.
        text = self.answers.pop(0) if self.answers else "no verdict"
        message = {"role": "assistant", "content": text}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        body = {"id": "judge", "object": "chat.completion", "created": 0, "model": "judge"}
        return httpx.Response(200, json={**body, "choices": [choice]})

    def client(self, **options: Any) -> AsyncOpenAI:
        options["http_client"] = httpx.AsyncClient(transport=httpx.MockTransport(self._respond))
        return AsyncOpenAI(**options)


def essay_response(*probabilities: float) -> dict:
    """How sure JEV is that the answer meets each scoring point."""
    return {
        "answers": {
            f"point{index}": {"noul": probability}
            for index, probability in enumerate(probabilities, 1)
        }
    }


def fill_blank_response(score: float, confidence: float | None = 0.95) -> dict:
    """A JEV score from 0 to 2 for a short answer."""
    given = {} if confidence is None else {"confidence": confidence}
    return {"answers": {"fb1": {"score": score, **given}}}


def question(
    *,
    route: str,
    expected: str = "",
    prompt: str = "Question",
    question_type: str = "short",
    qid: str = "q1",
    source_type: str = "book_exercise",
    options: dict[str, str] | None = None,
    practice_only: bool = False,
) -> PendingQuestion:
    """An exercise with its own grading route; ``options`` maps labels to texts."""
    provenance: dict[str, Any] = {"source_type": source_type, "exercise_id": f"ex-{qid}"}
    if practice_only:
        provenance["practice_only"] = True
    return PendingQuestion(
        question_id=qid,
        knowledge_point_id="kp1",
        module_id="m",
        prompt=prompt,
        question_type=question_type,
        expected_answer=expected,
        options=[PendingOption(label=key, body=body) for key, body in (options or {}).items()],
        provenance=provenance,
        grading_profile={"version": 1, "route": route},
    )


def plain_question(qid: str, prompt: str, expected: str) -> PendingQuestion:
    """A short question without a route, which the semantic judge grades."""
    return PendingQuestion(
        question_id=qid,
        knowledge_point_id="kp1",
        module_id="m",
        prompt=prompt,
        question_type="short",
        expected_answer=expected,
    )


def group_of(qid: str, *questions: PendingQuestion) -> PendingQuestion:
    return PendingQuestion(
        question_id=qid,
        knowledge_point_id="kp1",
        module_id="m",
        prompt="Group card",
        question_type="group",
        questions=list(questions),
    )


def learning_service() -> LearningService:
    """The account's own learning records, with the path ``path`` that has the objective ``kp1``."""
    point = KnowledgePoint(id="kp1", name="Units", type=KnowledgeType.CONCEPT, module_id="m")
    module = LearningModule(id="m", name="M", order=0, knowledge_points=[point])
    service = LearningService()
    # The review schedule skips an objective whose type the path does not know.
    types = {"kp1": KnowledgeType.CONCEPT}
    service.store.save(LearningProgress(book_id="path", modules=[module], knowledge_types=types))
    return service


def add_pdf_material(service: LearningService) -> None:
    """Attach a PDF for which no lesson was prepared, so ordinary grading is refused."""
    source = TopicSource(
        id="s1", kind="file", label="Book", metadata={"kb_name": "kb", "path": "book.pdf"}
    )
    service.store.mutate("path", lambda tx: tx.put_topic(TopicMetadata(path_id="path"), [source]))


async def first_grade(
    service: LearningService,
    pending: PendingQuestion,
    answer: str,
    *,
    jev: ScriptedJev | None = None,
    stored_answer: str | None = None,
    turn_id: str = "",
    scheduler=None,
):
    """Pose ``pending`` and commit what its own grader says of ``answer``.

    ``stored_answer`` is what the record keeps when the learner typed something else than the label.
    """
    _, interaction, _ = service.register_question("path", pending, turn_id=turn_id)
    outcome = await Grader(jev_client=jev).grade(pending, answer)
    _, graded, _ = service.grade_interaction(
        "path",
        question_id=interaction.interaction_id,
        answer=answer if stored_answer is None else stored_answer,
        scheduler=scheduler,
        _assessment={
            "state": fingerprint(interaction.model_dump()),
            "objectives": {
                pending.knowledge_point_id: objective_fingerprint(
                    service.store.load("path"), pending.knowledge_point_id
                )
            },
            "verdicts": {pending.question_id: service._book_exercise_receipt(outcome.to_dict())},
            "sources": {},
        },
    )
    return graded


def theta(service: LearningService) -> float:
    """The stored ability for ``kp1``, or its starting value."""
    progress = service.store.load("path")
    return progress.mastery_theta.get("kp1") or service._theta_for(progress, "kp1")


def _ask_user_event(prompt: str, bodies: dict[str, str]) -> dict:
    options = [{"label": label, "description": body} for label, body in bodies.items()]
    card = {"questions": [{"prompt": prompt, "options": options}]}
    return {"type": "tool_call", "metadata": {"tool_name": "ask_user", "args": card}}


async def posing_turn(prompt: str = "", bodies: dict[str, str] | None = None) -> str:
    """A turn stored in the account's conversations; with ``bodies`` it showed that card.

    Another card and another tool call come after it, so the right one has to be found.
    """
    from deeptutor.services.session import get_session_store

    store = get_session_store()
    session = await store.create_session("Legacy practice")
    turn = await store.create_turn(session["id"])
    if bodies is not None:
        other = {label: f"other {label}" for label in bodies}
        events = [
            _ask_user_event(prompt, bodies),
            _ask_user_event("Name the longest river.", other),
            {"type": "tool_call", "metadata": {"tool_name": "mastery_status", "args": {}}},
        ]
        await store.append_events(turn["id"], events)
    return turn["id"]
