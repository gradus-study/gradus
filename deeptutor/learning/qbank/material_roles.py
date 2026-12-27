"""Read registered material roles and exact exercise/page correspondences, without writes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any

from .store import QuestionBankStore, default_db_path

logger = logging.getLogger(__name__)
_ROLE_LABELS = {
    "question": "题目",
    "answer": "答案",
    "question_with_answer": "题目和答案",
}


@dataclass
class MaterialRoles:
    sources: list[dict[str, Any]] = field(default_factory=list)
    problems: list[dict[str, Any]] = field(default_factory=list)
    question_pages: set[tuple[str, str, int]] = field(default_factory=set)

    @classmethod
    def load(cls, kb_name: str, path: Path | None = None) -> MaterialRoles:
        path = path if path is not None else default_db_path()
        if not path.is_file():
            return cls()
        try:
            conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
        except sqlite3.Error as exc:
            raise OSError("Material registrations unavailable") from exc
        conn.row_factory = sqlite3.Row
        try:
            tables = {
                row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if "qb_sources" not in tables:
                return cls()
            names = [row[0] for row in conn.execute("SELECT DISTINCT kb_name FROM qb_sources")]
            # Include sources whose answer book belongs to the requested KB.
            sources = QuestionBankStore.read_exercise_sources(path, names)
            sources = [
                source
                for source in sources
                if kb_name in {source["kb_name"], source["solution_kb_name"]}
            ]
            problems = []
            if {"qb_exercise_problems", "qb_exercise_index", "qb_exercise_chapters"} <= tables:
                problems = []
                for source in sources:
                    for row in conn.execute(
                        "SELECT p.source_id, p.page_start, p.page_end, "
                        "p.chunk_ids_json, p.answer_page FROM qb_exercise_problems p "
                        "JOIN qb_exercise_index i USING(source_id) "
                        "JOIN qb_exercise_chapters c USING(source_id, chapter_key) "
                        "WHERE p.source_id=? AND i.status='ready' AND c.status='ok'",
                        (source["source_id"],),
                    ):
                        problem = dict(row)
                        try:
                            chunk_ids = json.loads(problem.pop("chunk_ids_json"))
                            if not isinstance(chunk_ids, list):
                                raise ValueError("chunk_ids_json is not a list")
                            problem["chunk_ids"] = {str(chunk_id) for chunk_id in chunk_ids}
                        except (TypeError, ValueError, json.JSONDecodeError) as exc:
                            logger.warning(
                                "Skipping malformed exercise problem %r chunk_ids_json: %s",
                                problem.get("source_id"),
                                exc,
                            )
                            continue
                        problems.append(problem)
            question_pages = set()
            item_columns = {row[1] for row in conn.execute("PRAGMA table_info(qb_items)")}
            if {"source_id", "document_key", "page_index", "status"} <= item_columns:
                for source in sources:
                    for row in conn.execute(
                        "SELECT document_key, page_index FROM qb_items "
                        "WHERE source_id=? AND status='active' AND page_index IS NOT NULL",
                        (source["source_id"],),
                    ):
                        question_pages.add(
                            (
                                source["kb_name"],
                                row["document_key"] or source["document_key"],
                                row["page_index"],
                            )
                        )
            return cls(sources, problems, question_pages)
        except sqlite3.Error as exc:
            raise OSError("Material registrations unavailable") from exc
        finally:
            conn.close()

    @staticmethod
    def _pages(row: Mapping[str, Any]) -> set[int]:
        from deeptutor.services.rag.pipelines.library_search.row_scope import _pages

        pages, _ = _pages(row)
        for member in row.get("members") or row.get("_window_members") or []:
            if isinstance(member, Mapping):
                pages.update(MaterialRoles._pages(member))
        return pages

    def classify(self, row: Mapping[str, Any], kb_name: str, *, figure: bool = False) -> str:
        if row.get("origin") in {"web", "attachment"}:
            return "none"
        pages = self._pages(row)
        document = row.get("document_key") or row.get("source_document_key")
        question = any((kb_name, document, page) in self.question_pages for page in pages)
        answer = False
        for source in self.sources:
            if (
                kb_name == (source["solution_kb_name"] or source["kb_name"])
                and document == source["solution_document_key"]
            ):
                answer = True
            if (kb_name, document) == (source["kb_name"], source["document_key"]):
                answer |= any(
                    start <= page <= end
                    for start, end in source["answer_page_index_ranges"]
                    for page in pages
                )
            for problem in self.problems:
                if problem["source_id"] != source["source_id"]:
                    continue
                if (kb_name, document) == (source["kb_name"], source["document_key"]):
                    question |= any(
                        problem["page_start"] <= page <= problem["page_end"] for page in pages
                    ) or row.get("chunk_id") in problem["chunk_ids"]
                if (kb_name, document) == (
                    source["solution_kb_name"] or source["kb_name"],
                    source["solution_document_key"] or source["document_key"],
                ):
                    answer |= problem["answer_page"] in pages
        if figure:
            return "answer" if answer else "none"
        return (
            "question_with_answer"
            if question and answer
            else ("answer" if answer else "question" if question else "none")
        )

    def merge(self, rows: Sequence[dict[str, Any]], kb_name: str) -> list[dict[str, Any]]:
        """Group retrieved fragments connected by registered pairs, keeping original rank."""
        parents = list(range(len(rows)))

        def root(index: int) -> int:
            while parents[index] != index:
                index = parents[index]
            return index

        for source in self.sources:
            for problem in self.problems:
                if problem["source_id"] != source["source_id"] or problem["answer_page"] is None:
                    continue
                questions, answers = [], []
                for index, row in enumerate(rows):
                    if row.get("origin") in {"web", "attachment"}:
                        continue
                    pages = self._pages(row)
                    if (
                        (kb_name, row.get("document_key"))
                        == (source["kb_name"], source["document_key"])
                        and row.get("material_role") in {"question", "question_with_answer"}
                        and (
                            row.get("chunk_id") in problem["chunk_ids"]
                            or any(
                                problem["page_start"] <= page <= problem["page_end"]
                                for page in pages
                            )
                        )
                    ):
                        questions.append(index)
                    if (
                        (kb_name, row.get("document_key"))
                        == (
                            source["solution_kb_name"] or source["kb_name"],
                            source["solution_document_key"] or source["document_key"],
                        )
                        and row.get("material_role") in {"answer", "question_with_answer"}
                        and (problem["answer_page"] in pages)
                    ):
                        answers.append(index)
                if questions and answers:
                    for index in [*questions, *answers]:
                        left, right = sorted((root(questions[0]), root(index)))
                        parents[right] = left
        groups: dict[int, list[dict[str, Any]]] = {}
        for index, row in enumerate(rows):
            groups.setdefault(root(index), []).append(dict(row))
        result = []
        for members in groups.values():
            merged = dict(members[0])
            if len(members) > 1:
                merged.update(
                    material_role="question_with_answer",
                    members=members,
                    text="\n\n".join(
                        f"[{_ROLE_LABELS.get(row.get('material_role'), '材料')}]\n{row['text']}"
                        for row in members
                    ),
                )
            result.append(merged)
        return result
