# MIT-licensed project file (not derived from DeepTutor sources).
"""Synthetic fakes for the exercise index: an in-memory index, a choice-answering JEV, a scripted rule writer.

No network, no real book text: every stem and answer used with these fakes is a synthetic marker string.
"""

from __future__ import annotations

import json
from typing import Any

from deeptutor.learning.book_exercise import (
    AnswerText,
    BookExercisePicker,
    ExerciseHistory,
    ExerciseSource,
)
from deeptutor.learning.exercise_index import IndexTarget


def source(**overrides: Any) -> ExerciseSource:
    """One enabled book with a solutions manual (what a configured course looks like)."""
    values: dict[str, Any] = {
        "source_id": "src-kb-a",
        "kb_name": "kb-a",
        "document_key": "doc-book",
        "solution_kb_name": "kb-a",
        "solution_document_key": "doc-solutions",
        "name": "SYNTH 书",
    }
    values.update(overrides)
    return ExerciseSource(**values)


class FakeSources:
    def __init__(self, sources: list[ExerciseSource] | None = None) -> None:
        self.sources = sources if sources is not None else [source()]
        self.calls: list[list[str]] = []

    def read(self, kb_names):
        self.calls.append(list(kb_names))
        return [item for item in self.sources if item.kb_name in set(kb_names)]


class FakeIndex:
    """An in-memory exercise index: ``{source_id: {"chapters": [...], "problems": {chapter_key: [...]}}}``."""

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}
        self.problem_reads: list[tuple[str, str]] = []

    def add(
        self,
        src: ExerciseSource,
        chapters: list[tuple[str, str, str]],
        problems: dict[str, list[dict[str, Any]]],
        *,
        status: str = "ready",
        fingerprint: str = "fp-book",
        answer_fingerprint: str = "fp-answers",
        config_hash: str | None = None,
        updated_at: float | None = None,
        rules_key: str = "rules-1",
    ) -> FakeIndex:
        self.entries[src.source_id] = {
            "status": status,
            "updated_at": updated_at,
            "rules_key": rules_key,
            "config_hash": config_hash if config_hash is not None else IndexTarget.of(src).config_hash,
            "fingerprint": fingerprint,
            "answer_fingerprint": answer_fingerprint,
            "chapters": [
                {"chapter_key": key, "title": title, "status": state, "ordinal": position}
                for position, (key, title, state) in enumerate(chapters, 1)
            ],
            "problems": problems,
        }
        return self

    def index(self, source_ids):
        return {
            sid: {k: v for k, v in entry.items() if k != "problems"}
            for sid, entry in self.entries.items()
            if sid in set(source_ids)
        }

    def problems(self, source_id, chapter_key):
        self.problem_reads.append((source_id, chapter_key))
        return list(self.entries.get(source_id, {}).get("problems", {}).get(chapter_key, []))


def problem(
    number: str,
    stem: str,
    *,
    answer: str = "",
    level: int | None = 3,
    page: int = 30,
    answer_page: int | None = 4,
    posable: bool = True,
) -> dict[str, Any]:
    return {
        "number": number,
        "ordinal": int(number) if number.isdigit() else 1,
        "page_start": page,
        "page_end": page,
        "chunk_ids": [f"chunk-{number}"],
        "stem": stem,
        "answer": AnswerText.normalize(answer),
        "answer_page": answer_page if answer else None,
        "level": level,
        "difficulty_source": "jev" if level is not None else "fallback",
        "posable": posable,
    }


class ChoiceJev:
    """Answers the one ``choice`` question with *choice* and records every body."""

    def __init__(self, choice: str = "c1") -> None:
        self.choice = choice
        self.bodies: list[dict] = []

    async def __call__(self, body: dict) -> dict:
        self.bodies.append(body)
        return {"answers": {key: {"choice": self.choice} for key in body["questions"]}}


class FakeFingerprints:
    def __init__(self, values: dict[tuple[str, str], str | None] | None = None) -> None:
        self.values = values or {}

    def fingerprint(self, kb_name, document_key):
        return self.values.get((kb_name, document_key), "fp-book" if document_key == "doc-book" else "fp-answers")


class FakeExerciseHistory:
    """A fixed ``ExerciseHistory``; the picker only ever calls ``read``."""

    def __init__(
        self,
        *,
        answer_shown: set[str] | frozenset[str] = frozenset(),
        attempted: dict[str, float] | None = None,
        skipped: set[str] | frozenset[str] = frozenset(),
        answers_seen_chapters: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        self.history = ExerciseHistory(
            answer_shown=frozenset(answer_shown),
            attempted=dict(attempted or {}),
            skipped=frozenset(skipped),
            answers_seen_chapters=frozenset(answers_seen_chapters),
        )
        self.reads = 0

    def read(self) -> ExerciseHistory:
        self.reads += 1
        return self.history


def single_exercise_picker(stem: str, answer: str, *, level: int = 3, jev: ChoiceJev | None = None) -> BookExercisePicker:
    """A picker whose only configured chapter holds one exercise and its answer."""
    src = source()
    index = FakeIndex().add(src, [("1", "第1章 SYNTH", "ok")], {"1": [problem("1", stem, answer=answer, level=level)]})
    return BookExercisePicker(
        jev=jev or ChoiceJev(),
        knowledge_bases=("kb-a",),
        exercise_sources=FakeSources([src]),
        index=index,
    )


class ScriptedWriter:
    """A fake :class:`RuleWriter`: replies in order (dicts are sent as JSON), recording each message list."""

    def __init__(self, replies: list[Any]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, str]]] = []

    async def reply(self, messages):
        self.seen.append(list(messages))
        if not self.replies:
            raise RuntimeError("no scripted reply left")
        value = self.replies.pop(0)
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
