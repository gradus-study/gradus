"""Judge eight invented chemistry turns across two conversations using the configured model.

Delete when: the student-model switch is enabled in production and the trial is reviewed.

Run only in the test environment: python scripts/mastery_judgement_trial.py --out trial.jsonl
Requests, streamed answers, outcomes and estimated token costs go to the chosen JSONL file.
The script uses temporary learning and conversation databases, never existing student records.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace

from deeptutor.learning import earlier_turns, mastery_judgement
from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.models import KnowledgePoint, LearningModule
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.learning.service import LearningService
from deeptutor.learning.storage import LearningStore
from deeptutor.services.session.events import SessionScope
from deeptutor.services.session.ports import adapt_session_store
from deeptutor.services.session.sqlite_store import SQLiteSessionStore


class Trial:
    """Record only invented messages and provider responses, excluding client credentials."""

    TURNS = (
        ("Predict the shift when reactant is added.", "Adding reactant shifts toward products."),
        ("Explain using the reaction quotient.", "Q falls below K, so forward reaction dominates."),
        ("What happens when product is removed?", "Q decreases and the equilibrium shifts right."),
        ("Does a catalyst change equilibrium?", "A catalyst increases K and gives more products."),
        ("Reconsider a catalyst.", "It speeds both directions equally and does not change K."),
        ("For an exothermic forward reaction, heat it.", "Heating favours the reverse reaction."),
        (
            "Does adding inert gas at fixed volume shift it?",
            "Partial pressures stay fixed: no shift.",
        ),
        (
            "Compress a gas mixture with fewer product moles.",
            "Compression favours products: Q falls.",
        ),
    )

    def __init__(self, out: Path) -> None:
        self.out = out

    def record(self, kind: str, payload: dict) -> None:
        with self.out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": kind, **payload}, ensure_ascii=False) + "\n")

    async def run(self) -> None:
        original_builder = mastery_judgement.build_openai_client
        original_reader = earlier_turns.session_reader
        trial = self

        class Completions:
            def __init__(self, real):
                self.real = real

            async def create(self, **kwargs):
                trial.record("request", kwargs)
                stream = await self.real.create(**kwargs)

                class Response:
                    def __aiter__(self):
                        async def chunks():
                            async for chunk in stream:
                                trial.record("response", chunk.model_dump(mode="json"))
                                yield chunk

                        return chunks()

                    async def close(self):
                        await stream.close()

                return Response()

        def build(config):
            client = original_builder(config)
            return SimpleNamespace(
                chat=SimpleNamespace(completions=Completions(client.chat.completions))
            )

        mastery_judgement.build_openai_client = build
        try:
            with tempfile.TemporaryDirectory(prefix="gradus-chemistry-trial-") as root:
                scope = SessionScope("invented-chemistry-student", "invented-workspace")
                chat = SQLiteSessionStore(Path(root) / "invented-chat.sqlite3", session_scope=scope)
                earlier_turns.session_reader = lambda: adapt_session_store(chat).reader
                store = LearningStore(Path(root) / "invented-learning", scope=scope)
                course, _, _ = CourseStore(store).create_course(
                    discipline="chemistry",
                    canonical_name="Invented chemistry student",
                    user_id=scope.user_id,
                )
                progress = store.load(course.path_id)
                conditions = [
                    "For a specified concentration change, predict the shift using Q versus K.",
                    "Predict the effect of temperature, catalyst or gas compression on equilibrium.",
                ]
                progress.modules = [
                    LearningModule(
                        id="equilibrium",
                        name="Chemical equilibrium",
                        order=0,
                        knowledge_points=[
                            KnowledgePoint(
                                id="shift",
                                name="Equilibrium shifts",
                                type="concept",
                                module_id="equilibrium",
                                kind="concept",
                                weight="normal",
                                objective_conditions=conditions,
                                objective_conditions_status="ok",
                                objective_conditions_version="invented-trial",
                            )
                        ],
                    )
                ]
                store.save(progress)
                learning = LearningService(store)
                session = None
                for index, (tutor, student) in enumerate(self.TURNS):
                    if index % 4 == 0:
                        session = await chat.create_session(title="Invented chemistry practice")
                    turn = await chat.create_turn(session["id"], "tm_mastery")
                    await chat.add_message(session["id"], "assistant", tutor)
                    await chat.add_message(
                        session["id"], "user", student, metadata={"turn_id": turn["id"]}
                    )
                    await chat.update_turn_status(turn["id"], "completed")
                    result = await mastery_judgement.MasteryJudge(learning).judge_turn(
                        path_id=course.path_id,
                        session_id=session["id"],
                        turn_id=turn["id"],
                        kp_ids=["shift"],
                    )
                    payload = {
                        "turn": index + 1,
                        **asdict(result),
                    }
                    self.record("outcome", payload)
                    print(json.dumps(payload, ensure_ascii=False))
        finally:
            mastery_judgement.build_openai_client = original_builder
            earlier_turns.session_reader = original_reader


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if not ObjectiveConditions.enabled():
        parser.error("set DEEPTUTOR_STUDENT_MODEL_ENABLED=true before running the paid trial")
    asyncio.run(Trial(args.out).run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
