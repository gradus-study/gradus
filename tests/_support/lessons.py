# MIT-licensed project file (not derived from DeepTutor sources).
"""A signed-in account's pages, and the learning records that its conversations leave."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from fastapi import Depends, FastAPI
import httpx

from deeptutor.access.account import account_context, resolve_user
from deeptutor.api.routers import courses, sessions, task_board
from deeptutor.api.routers.auth import require_auth
from deeptutor.learning.course_store import BindingDraft
from deeptutor.learning.learning_data import LearningDataStore
from deeptutor.learning.learning_ingest import IngestRequest
from deeptutor.learning.models import KnowledgePoint, LearningModule, PendingQuestion
from deeptutor.learning.service import LearningService
from deeptutor.services.auth import create_token


class Pages:
    """The routes of conversations, courses and tasks, used by one account."""

    def __init__(self, account_id: str) -> None:
        self.account_id = account_id
        self._app = FastAPI()
        for name, router in {
            "sessions": sessions.router,
            "courses": courses.router,
            "task-board": task_board.router,
        }.items():
            self._app.include_router(
                router, prefix=f"/{name}", dependencies=[Depends(require_auth)]
            )

    async def request(self, method: str, path: str, **options: Any) -> httpx.Response:
        account = resolve_user(self.account_id)
        token = create_token(account.username, account.role, account.id)

        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(transport=transport, base_url="http://offline") as client:
                return await client.request(
                    method, path, headers={"Authorization": f"Bearer {token}"}, **options
                )

        # A task of its own, so that the account of the request does not become the test's.
        return await asyncio.create_task(send())

    async def ok(self, method: str, path: str, **options: Any) -> dict:
        response = await self.request(method, path, **options)
        return response.raise_for_status().json()


class Course:
    """A course of the account with a confirmed outline, and the conversations about it."""

    def __init__(self, pages: Pages, course_id: str, path_id: str) -> None:
        self.pages, self.id, self.path_id = pages, course_id, path_id

    @classmethod
    async def create(cls, pages: Pages, name: str, points: Sequence[str]) -> Course:
        body = {"discipline": "math", "canonical_name": name}
        created = (await pages.ok("POST", "/courses", json=body))["course"]
        with account_context(pages.account_id):
            store = LearningService().store
            progress = store.load(created["path_id"])
            points = [
                KnowledgePoint(id=point, name=point, type="concept", module_id="m")
                for point in points
            ]
            progress.modules = [
                LearningModule(id="m", name="Module", order=1, knowledge_points=points)
            ]
            store.save(progress)
        await pages.ok("POST", f"/courses/{created['course_id']}/confirm")
        return cls(pages, created["course_id"], created["path_id"])

    async def conversation(self) -> str:
        opened = await self.pages.ok("POST", f"/courses/{self.id}/sessions")
        return opened["session"]["id"]

    def explain(self, session_id: str, turn_id: str, point: str) -> None:
        """Keep that this turn explained the point to the end, as a finished turn reports it."""
        with account_context(self.pages.account_id):
            LearningService().store._application.commit_turn(
                session_id=session_id,
                turn_id=turn_id,
                mode="study",
                draft=BindingDraft(
                    state="bound", source="user_pick", course_id=self.id, confirmed=True
                ),
                proposal=None,
                jev=None,
            )
            explained = {
                "kp_id": point,
                "relation": "teach",
                "coverage": "complete",
                "learner_said": "A question was asked",
                "taught": "A fact was explained",
            }
            report = {
                "schema": "tm.learning_event.v3",
                "session_id": session_id,
                "turn_id": turn_id,
                "course_id": self.id,
                "seq": 0,
                "event_type": "turn_focus",
                "kp_id": point,
                "payload": {"points": [explained], "navigation": "next"},
            }
            kept = LearningDataStore().ingest(
                IngestRequest(
                    session_id=session_id,
                    turn_id=turn_id,
                    course_id=self.id,
                    user_id=self.pages.account_id,
                    workspace_id="",
                    learner_message="A question was asked",
                    candidate_kp_ids=frozenset({point}),
                    events=[report],
                )
            )
            assert kept.status == "ok"

    def pose(self, session_id: str, turn_id: str, question_id: str, point: str) -> None:
        """A question on a card; the right answer is B."""
        question = PendingQuestion(
            question_id=question_id,
            knowledge_point_id=point,
            prompt="Which one is right?",
            question_type="choice",
            options=["A: the first", "B: the second"],
            expected_answer="B",
            explanation="By definition.",
        )
        with account_context(self.pages.account_id):
            LearningService().register_question(
                self.path_id, question, session_id=session_id, turn_id=turn_id
            )

    def answer(self, session_id: str, turn_id: str, question_id: str, answer: str) -> None:
        with account_context(self.pages.account_id):
            LearningService().grade_interaction(
                self.path_id,
                answer=answer,
                question_id=question_id,
                session_id=session_id,
                turn_id=turn_id,
            )

    def questions(self) -> dict[str, str]:
        """The questions of the course and what became of them."""
        with account_context(self.pages.account_id):
            questions = LearningService().store.list_interactions(self.path_id)
        return {question.interaction_id: question.status.value for question in questions}

    def explained(self, *points: str) -> dict[str, str]:
        """How far each point got in the explanations and answers that are still kept."""
        with account_context(self.pages.account_id):
            states = LearningService().read_point_learning_states(self.id, list(points))
        return {point: states[point].state for point in points}

    def mastery(self) -> dict[str, float]:
        with account_context(self.pages.account_id):
            return dict(LearningService().store.load(self.path_id).mastery_levels)
