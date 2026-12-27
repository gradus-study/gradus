"""Follow theorem/lemma citations to their statement chunks.

After the first JEV round, the top three chunks with J >= 2.0 are read for
numbered citations ("Theorem 2.41", "引理 3.2.1", ...). For each, the chunk of
the same document that opens with that numbered statement (first non-empty
line or block heading) joins the pool as a neighbour seat and is judged once.
At most three chunks per question; they count against the neighbour cap (12).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
import sqlite3
from typing import Any

from .chunk_types import ChunkIdentity
from .position import _ROW_COLUMNS, chunk_row_from_db

_KINDS_EN = {
    "theorem": "theorem",
    "lemma": "lemma",
    "corollar": "corollary",
    "proposition": "proposition",
    "definition": "definition",
}
_KINDS_ZH = {
    "定理": "theorem",
    "引理": "lemma",
    "推论": "corollary",
    "命题": "proposition",
    "定义": "definition",
}
_EN_WORDS = {
    "theorem": r"theorems?",
    "lemma": r"lemmas?",
    "corollary": r"corollar(?:y|ies)",
    "proposition": r"propositions?",
    "definition": r"definitions?",
}
# x.y or x.y.z; "2.41.3" is never read as "2.41": (?!\.?\d).
_NUMBER = r"\d+(?:\.\d+){1,2}(?!\.?\d)"
# Plural keywords and lists ("Theorems 2.40 and 2.35", "定理 2.3 和 2.4").
# A list item must be a bare number, so formula numbers "(2.4)" and page
# numbers ("p. 45", no x.y) never count.
_SEPARATOR = r"\s*(?:,|，|、|\band\b|\bor\b|和|与|及|或)\s*"
_CITATION = re.compile(
    rf"(?:\b(?P<en>{'|'.join(_EN_WORDS.values())})\s+"
    rf"|(?P<zh>{'|'.join(_KINDS_ZH)})\s*)"
    rf"(?P<numbers>{_NUMBER}(?:{_SEPARATOR}{_NUMBER})*)",
    re.IGNORECASE,
)
_ITEM = re.compile(_NUMBER)
_LEADING = "#* \t\r\n\u3000"


def _english_kind(word: str) -> str:
    folded = word.casefold()
    for prefix, kind in _KINDS_EN.items():
        if folded.startswith(prefix):
            return kind
    return folded


def citation_numbers(text: str) -> tuple[tuple[str, str], ...]:
    """``(kind, number)`` citations in order, deduplicated; numbers need ``x.y``."""
    found: list[tuple[str, str]] = []
    for match in _CITATION.finditer(str(text or "")):
        if match.group("en"):
            kind = _english_kind(match.group("en"))
        else:
            kind = _KINDS_ZH[match.group("zh")]
        for number in _ITEM.findall(match.group("numbers")):
            item = (kind, number)
            if item not in found:
                found.append(item)
    return tuple(found)


def _opening_pattern(kind: str, number: str) -> re.Pattern[str]:
    """Keyword + number ("Theorem 2.41.") or number + keyword ("2.40 Theorem")."""
    english = _EN_WORDS.get(kind, re.escape(kind))
    chinese = "|".join(word for word, value in _KINDS_ZH.items() if value == kind)
    keyword_first = rf"(?:\b(?:{english})\s+|(?:{chinese})\s*)"
    escaped = rf"{re.escape(number)}(?!\.?\d)"
    number_first = rf"{escaped}\.?\s*(?:(?:{english})\b|(?:{chinese}))"
    return re.compile(rf"^(?:{keyword_first}{escaped}|{number_first})", re.IGNORECASE)


def _first_line(content: str) -> str:
    for line in str(content or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def opens_with(row: dict[str, Any], kind: str, number: str) -> bool:
    """Whether the row's heading or first non-empty line opens with the citation."""
    pattern = _opening_pattern(kind, number)
    for text in (str(row.get("section") or ""), _first_line(str(row.get("content") or ""))):
        if pattern.match(text.lstrip(_LEADING)):
            return True
    return False


def _score(row: dict[str, Any]) -> float | None:
    value = row.get("jev_score")
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def citation_follow(
    triggers: Sequence[dict[str, Any]],
    corpus: Sequence[dict[str, Any]],
    *,
    min_score: float = 2.0,
    trigger_count: int = 3,
    max_follow: int = 3,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(followed row copies, trace)`` for the top cited statements.

    Triggers: rows with a numeric ``jev_score >= min_score``, best first (ties
    keep input order), the first ``trigger_count``. For each trigger's
    citations in text order, the first ``corpus`` row of the same
    ``document_key`` that opens with the citation (and is neither a trigger
    nor already followed) is followed, up to ``max_follow`` in total.
    """
    scored = [
        (index, row, score)
        for index, row in enumerate(triggers)
        if (score := _score(row)) is not None and score >= float(min_score)
    ]
    scored.sort(key=lambda item: (-item[2], item[0]))
    chosen = [row for _index, row, _score_value in scored[: max(0, int(trigger_count))]]
    trigger_ids = {ChunkIdentity.of(row)[0] for row in chosen}
    followed: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    taken: set[str] = set()
    limit = max(0, int(max_follow))
    for trigger in chosen:
        if len(followed) >= limit:
            break
        trigger_id = ChunkIdentity.of(trigger)[0]
        document_key = str(trigger.get("document_key") or "")
        for kind, number in citation_numbers(str(trigger.get("content") or "")):
            if len(followed) >= limit:
                break
            for row in corpus:
                if str(row.get("document_key") or "") != document_key:
                    continue
                row_id = ChunkIdentity.of(row)[0]
                if row_id in trigger_ids or row_id in taken:
                    continue
                if not opens_with(row, kind, number):
                    continue
                taken.add(row_id)
                followed.append(dict(row))
                trace.append(
                    {"from": trigger_id, "citation": f"{kind} {number}", "chunk_id": row_id}
                )
                break
    return followed, trace


def load_citation_corpus(
    db_path: Path,
    triggers: Sequence[dict[str, Any]],
    *,
    min_score: float = 2.0,
    trigger_count: int = 3,
) -> list[dict[str, Any]]:
    """Rows of the triggers' documents whose heading or text mentions a cited number.

    A cheap SQL prefilter (``instr`` on the number) for ``citation_follow``;
    the opening rule is applied there. Rows have the ``load_exercise_rows``
    shape.
    """
    from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

    scored = [
        (index, row, score)
        for index, row in enumerate(triggers)
        if (score := _score(row)) is not None and score >= float(min_score)
    ]
    scored.sort(key=lambda item: (-item[2], item[0]))
    wanted: dict[str, set[str]] = {}
    for _index, row, _value in scored[: max(0, int(trigger_count))]:
        numbers = {number for _kind, number in citation_numbers(str(row.get("content") or ""))}
        if numbers:
            wanted.setdefault(str(row.get("document_key") or ""), set()).update(numbers)
    if not wanted:
        return []
    connection = storage.connect_database(Path(db_path), read_only=True)
    rows: list[dict[str, Any]] = []
    try:
        storage.assert_current_schema(connection)
        for document_key, numbers in wanted.items():
            ordered = sorted(numbers)
            mention = " OR ".join(
                "instr(coalesce(section,''), ?) > 0 OR instr(substr(content, 1, 400), ?) > 0"
                for _ in ordered
            )
            params: list[Any] = [document_key]
            for number in ordered:
                params.extend([number, number])
            fetched = connection.execute(
                f"SELECT {_ROW_COLUMNS} FROM chunks WHERE document_key = ? AND ({mention}) ORDER BY id",
                params,
            ).fetchall()
            rows.extend(chunk_row_from_db(item) for item in fetched)
    except sqlite3.Error:
        raise
    finally:
        connection.close()
    return rows


__all__ = ["citation_follow", "citation_numbers", "load_citation_corpus", "opens_with"]
