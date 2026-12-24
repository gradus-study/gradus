"""Persistence for the question bank: sources, items, solutions, knowledge-point labels.

One global database at ``<admin workspace>/question_bank/qb.sqlite3`` (not inside a knowledge-base version directory,
not in a learner's ``mastery.sqlite3``). Writers are ``upsert_batch`` (deployer tooling), ``mark_stale`` and the
exercise-index writer; the admin writes sources. Readers get items without answers from ``QuestionBankService`` and
solutions only through ``get_solution``.

Re-importing never silently resets curated state: ``add_source`` changes only the fields it is given, an item keeps
its status and a solution keeps its verification status unless the row states one, and only knowledge-point labels
with origin ``import`` are replaced.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from deeptutor.learning.qbank.schema import (
    ANSWER_STATUSES,
    DISPLAY_MODES,
    ITEM_KINDS,
    ITEM_STATUSES,
    PAGE_RANGE_ORIGINS,
    PRACTICE_KINDS,
    PRACTICE_LEVELS,
    QTYPES,
    SOLUTION_ORIGINS,
    SOURCE_KINDS,
    VERIFIABILITY,
    VERIFICATION_STATUSES,
    ensure_schema,
)
from deeptutor.multi_user.paths import get_admin_path_service

#: Version of the ``item_id`` formula. ``exercise_id`` in learner records depends on it: never change it silently.
ITEM_ID_VERSION = 1

#: Preference when several solutions exist for one item: lower is used first.
_ORIGIN_PREFERENCE = {"official": 0, "in_book": 1, "companion": 2, "third_party": 3, "ai_generated": 4}

_UNSET: Any = object()

#: Database files whose schema this process already ensured (a deleted file is ensured again).
_READY: set[str] = set()

_ITEM_REQUIRED = ("number_label", "stem", "qtype", "verifiability")
_SOLUTION_REQUIRED = ("number_label", "origin")


def item_id_for(source_id: str, number_label: str, variant: str = "") -> str:
    """Stable item id: first 32 hex of ``sha256("source_id|number_label|variant")`` (ITEM_ID_VERSION 1)."""
    return hashlib.sha256(f"{source_id}|{number_label}|{variant}".encode()).hexdigest()[:32]


def solution_id_for(item_id: str, origin: str, solution_ref: str = "") -> str:
    """Stable solution id: first 32 hex of ``sha256("item_id|origin|solution_ref")``."""
    return hashlib.sha256(f"{item_id}|{origin}|{solution_ref}".encode()).hexdigest()[:32]


def effective_attribution(name: str, attribution: str, edition: str) -> str:
    """The credit line a learner sees in the reference column: the source's own attribution, or the book name
    followed by its edition when none was entered."""
    given = (attribution or "").strip()
    if given:
        return given
    return " ".join(part for part in ((name or "").strip(), (edition or "").strip()) if part)


def default_db_path() -> Path:
    return get_admin_path_service().get_workspace_dir() / "question_bank" / "qb.sqlite3"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def natural_key(text: str) -> list[Any]:
    """Sort key that orders digit runs numerically: ``ch2`` before ``ch10``."""
    return [(0, int(part), "") if part.isdecimal() else (1, 0, part) for part in re.split(r"(\d+)", text) if part]


def _marks(values: Sequence[Any]) -> str:
    return ", ".join("?" for _ in values)


def _check_choice(value: Any, allowed: Sequence[str], what: str) -> None:
    if value not in allowed:
        raise ValueError(f"unknown {what}: {value!r}")


#: Bounds of ``answer_page_index_ranges``: at most this many ranges, page indexes below ``MAX_PAGE_INDEX``.
MAX_PAGE_RANGES = 64
MAX_PAGE_INDEX = 100_000
#: Source ids per ``IN (...)`` list: SQLite's default variable limit is 999, and a bank can outgrow it.
_SQL_ID_BATCH = 500


def _page_index(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < MAX_PAGE_INDEX:
        raise ValueError(f"{what} must be an integer page index between 0 and {MAX_PAGE_INDEX - 1}")
    return value


def _page_origin(value: Any, what: str) -> str:
    _check_choice(value, PAGE_RANGE_ORIGINS, what)
    return str(value)


def _confidence(value: Any, what: str) -> float | None:
    """A detection confidence in 0..1, or ``None`` when the range was entered by hand."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"{what} must be a number between 0 and 1")
    return float(value)


def normalize_page_ranges(value: Any) -> list[list[int]]:
    """Validated ``[[start, end], ...]`` (inclusive, 0-based page indexes), sorted, overlapping or adjacent ranges
    merged. Raises ``ValueError`` on anything else (a bad range is refused, never dropped)."""
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or len(value) > MAX_PAGE_RANGES:
        raise ValueError(f"answer_page_index_ranges must be a list of at most {MAX_PAGE_RANGES} [start, end] pairs")
    pairs: list[tuple[int, int]] = []
    for pair in value:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("each answer page range must be a [start, end] pair")
        start, end = _page_index(pair[0], "range start"), _page_index(pair[1], "range end")
        if start > end:
            raise ValueError("an answer page range must have start <= end")
        pairs.append((start, end))
    merged: list[list[int]] = []
    for start, end in sorted(pairs):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def page_ranges_of(row: Any) -> list[list[int]]:
    """The answer page ranges stored on a source row (an unreadable value reads as none)."""
    try:
        raw = json.loads(row["answer_page_index_ranges_json"] or "[]")
        return normalize_page_ranges(raw)
    except (KeyError, IndexError, TypeError, ValueError):
        return []


class QuestionBankStore:
    """SQLite store; every call opens its own short-lived connection."""

    def __init__(self, path: Path | None = None, *, read_only: bool = False) -> None:
        self.path = Path(path) if path is not None else default_db_path()
        if read_only:
            # Dry-run inspection of an existing database: no directory creation, no WAL pragma, no schema
            # migration. Reading is the caller's responsibility; a write through this handle is a bug.
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        key = str(self.path.resolve())
        if key in _READY and self.path.exists():
            return
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            ensure_schema(conn)
        _READY.add(key)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    # ---- the book exercise picker's read-only view ----------------------------------------------

    @staticmethod
    def read_exercise_sources(path: Path, kb_names: Sequence[str]) -> list[dict[str, Any]]:
        """Registered exercise sources the book picker may search, read **read-only** (no schema creation).

        A source qualifies when it is enabled, of a known kind, bound to a question document and its ``kb_name``
        is one of ``kb_names``. Each row carries its solution book, answer page ranges,
        ``exercises_include_answers`` and its chapter spans ``{chapter_key: (start, end)}``. A bank older than a
        column reads that column as its default. ``FileNotFoundError`` when the bank does not exist; a corrupt
        answer range list raises ``ValueError`` (a corrupt exclusion must never read as "none").
        """
        if not Path(path).is_file():
            raise FileNotFoundError(str(path))
        names = [str(name) for name in kb_names if name]
        if not names:
            return []
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(qb_sources)")}
            if not columns:
                return []
            wanted = (
                ("source_id", "''"),
                ("name", "''"),
                ("kind", "'textbook'"),
                ("subject", "''"),
                ("kb_name", "NULL"),
                ("document_key", "NULL"),
                ("solution_kb_name", "NULL"),
                ("solution_document_key", "NULL"),
                ("answer_page_index_ranges_json", "'[]'"),
                ("exercises_include_answers", "0"),
                ("enabled", "0"),
            )
            pick = ", ".join(c if c in columns else f"{d} AS {c}" for c, d in wanted)
            # A bank older than the ``kind`` column has only textbook-era rows: the missing column reads as its
            # default and there is nothing to filter on. Reference it in the WHERE clause only when it exists.
            where = [f"kb_name IN ({_marks(names)})"]
            params: list[Any] = [*names]
            if "kind" in columns:
                where.append(f"kind IN ({_marks(SOURCE_KINDS)})")
                params.extend(SOURCE_KINDS)
            order = "created_at, source_id" if "created_at" in columns else "source_id"
            rows = conn.execute(
                f"SELECT {pick} FROM qb_sources WHERE {' AND '.join(where)} ORDER BY {order}",
                params,
            ).fetchall()
            usable = [
                row for row in rows
                if row["enabled"] and row["document_key"]
            ]
            spans: dict[str, dict[str, tuple[int, int]]] = {}
            has_spans = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'qb_chapter_spans'"
            ).fetchone()
            if usable and has_spans:
                ids = [str(row["source_id"]) for row in usable]
                for start in range(0, len(ids), _SQL_ID_BATCH):
                    batch = ids[start : start + _SQL_ID_BATCH]
                    for span in conn.execute(
                        "SELECT source_id, chapter_key, page_index_start, page_index_end FROM qb_chapter_spans "
                        f"WHERE source_id IN ({_marks(batch)})",
                        batch,
                    ):
                        spans.setdefault(str(span["source_id"]), {})[str(span["chapter_key"])] = (
                            int(span["page_index_start"]),
                            int(span["page_index_end"]),
                        )
        finally:
            conn.close()
        out: list[dict[str, Any]] = []
        for row in usable:
            raw = row["answer_page_index_ranges_json"]
            try:
                ranges = normalize_page_ranges(json.loads(raw if raw is not None else "[]"))
            except ValueError as exc:
                raise ValueError(f"corrupt answer_page_index_ranges for source {row['source_id']!r}") from exc
            out.append(
                {
                    "source_id": str(row["source_id"]),
                    "name": str(row["name"] or ""),
                    "kind": str(row["kind"] or "textbook"),
                    "subject": str(row["subject"] or ""),
                    "kb_name": str(row["kb_name"]),
                    "document_key": str(row["document_key"]),
                    "solution_kb_name": str(row["solution_kb_name"] or ""),
                    "solution_document_key": str(row["solution_document_key"] or ""),
                    "answer_page_index_ranges": ranges,
                    "exercises_include_answers": bool(row["exercises_include_answers"]),
                    "chapter_spans": spans.get(str(row["source_id"]), {}),
                }
            )
        return out

    # ---- writes -------------------------------------------------------------------------------

    def add_source(
        self,
        source_id: str,
        *,
        name: str,
        kind: str,
        kb_name: str | None = _UNSET,
        document_key: str | None = _UNSET,
        solution_kb_name: str | None = _UNSET,
        solution_document_key: str | None = _UNSET,
        answer_page_index_ranges: Sequence[Sequence[int]] | None = _UNSET,
        answer_page_origin: str = _UNSET,
        answer_page_confidence: float | None = _UNSET,
        printed_page_one_index: int | None = _UNSET,
        chapter_spans: dict[str, tuple[int, int]] | None = _UNSET,
        chapter_origins: dict[str, str] | None = None,
        chapter_confidences: dict[str, float | None] | None = None,
        enabled: bool = _UNSET,
        subject: str = _UNSET,
        edition: str = _UNSET,
        url: str = _UNSET,
        adapter: str = _UNSET,
        adapter_version: str = _UNSET,
        license_name: str = _UNSET,
        license_url: str = _UNSET,
        attribution: str = _UNSET,
        exercises_include_answers: bool = _UNSET,
        lang: str = _UNSET,
        fetched_at: float | None = _UNSET,
        display_mode: str = _UNSET,
        owner_user_id: str | None = _UNSET,
        import_status: str = _UNSET,
    ) -> None:
        """Register a source. On an existing ``source_id`` only ``name``, ``kind`` and the fields passed change.

        A new source starts disabled; ``enabled`` is touched on an existing one only when given.
        ``solution_kb_name`` / ``solution_document_key`` name a separate answer book (see ``schema.ADDED_COLUMNS``).
        ``answer_page_index_ranges`` replaces the answer pages of the question book (``normalize_page_ranges``).
        ``answer_page_origin`` / ``answer_page_confidence`` say who entered those answer pages and how sure the
        automatic detection was; ``printed_page_one_index`` is the 0-based page index of printed page 1.
        ``chapter_spans`` (with ``chapter_origins`` / ``chapter_confidences``) replaces the chapter page spans in
        the same transaction, so a source and its spans never disagree; an empty dict clears them.
        """
        _check_choice(kind, SOURCE_KINDS, "source kind")
        if display_mode is not _UNSET:
            _check_choice(display_mode, DISPLAY_MODES, "display mode")
        span_rows = (
            None
            if chapter_spans is _UNSET
            else self._chapter_span_rows(source_id, chapter_spans, chapter_origins, chapter_confidences)
        )
        given: dict[str, Any] = {
            "kb_name": kb_name,
            "document_key": document_key,
            "solution_kb_name": solution_kb_name,
            "solution_document_key": solution_document_key,
            "answer_page_origin": (
                _UNSET if answer_page_origin is _UNSET else _page_origin(answer_page_origin, "page range origin")
            ),
            "answer_page_confidence": (
                _UNSET if answer_page_confidence is _UNSET else _confidence(answer_page_confidence, "confidence")
            ),
            "printed_page_one_index": printed_page_one_index,
            "enabled": enabled,
            "subject": subject,
            "edition": edition,
            "url": url,
            "adapter": adapter,
            "adapter_version": adapter_version,
            "license": license_name,
            "license_url": license_url,
            "attribution": attribution,
            "exercises_include_answers": exercises_include_answers,
            "lang": lang,
            "fetched_at": fetched_at,
            "display_mode": display_mode,
            "owner_user_id": owner_user_id,
            "import_status": import_status,
        }
        if printed_page_one_index is not _UNSET and printed_page_one_index is not None:
            _page_index(printed_page_one_index, "printed_page_one_index")
        given = {k: (int(v) if isinstance(v, bool) else v) for k, v in given.items() if v is not _UNSET}
        if answer_page_index_ranges is not _UNSET:
            given["answer_page_index_ranges_json"] = _json(normalize_page_ranges(answer_page_index_ranges))
        now = time.time()
        with self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM qb_sources WHERE source_id = ?", (source_id,)).fetchone()
            if exists:
                changes = {"name": name, "kind": kind, **given, "updated_at": now}
                assignments = ", ".join(f"{column} = ?" for column in changes)
                conn.execute(f"UPDATE qb_sources SET {assignments} WHERE source_id = ?", [*changes.values(), source_id])
            else:
                row = {"source_id": source_id, "name": name, "kind": kind, **given, "created_at": now, "updated_at": now}
                columns = ", ".join(row)
                conn.execute(f"INSERT INTO qb_sources ({columns}) VALUES ({_marks(list(row))})", list(row.values()))
            if span_rows is not None:
                self._write_chapter_spans(conn, source_id, span_rows)
            conn.commit()

    def create_source(self, source_id: str, *, name: str, kind: str, **fields: Any) -> bool:
        """Insert a new source; return ``False`` (changing nothing) when ``source_id`` already exists.

        Unlike ``add_source`` this never overwrites: the uniqueness check is the primary key itself, so two
        concurrent creates of the same id cannot both succeed.
        ``chapter_spans`` / ``chapter_origins`` / ``chapter_confidences`` are written with the source, in one
        transaction.
        """
        _check_choice(kind, SOURCE_KINDS, "source kind")
        if fields.get("display_mode") is not None:
            _check_choice(fields["display_mode"], DISPLAY_MODES, "display mode")
        spans = fields.pop("chapter_spans", _UNSET)
        span_rows = (
            None
            if spans is _UNSET
            else self._chapter_span_rows(
                source_id,
                spans,
                fields.pop("chapter_origins", None),
                fields.pop("chapter_confidences", None),
            )
        )
        fields.pop("chapter_origins", None)
        fields.pop("chapter_confidences", None)
        if "answer_page_index_ranges" in fields:
            fields["answer_page_index_ranges_json"] = _json(
                normalize_page_ranges(fields.pop("answer_page_index_ranges"))
            )
        now = time.time()
        row = {
            "source_id": source_id,
            "name": name,
            "kind": kind,
            **{k: (int(v) if isinstance(v, bool) else v) for k, v in fields.items()},
            "created_at": now,
            "updated_at": now,
        }
        with self._connect() as conn:
            try:
                conn.execute(
                    f"INSERT INTO qb_sources ({', '.join(row)}) VALUES ({_marks(list(row))})", list(row.values())
                )
                if span_rows is not None:
                    self._write_chapter_spans(conn, source_id, span_rows)
            except sqlite3.IntegrityError:
                return False
            conn.commit()
        return True

    def set_source_enabled(self, source_id: str, enabled: bool) -> bool:
        """Switch one source on or off without touching its kind or any other field.

        A row left behind by the removed importer keeps an unknown ``kind``; ``add_source`` validates
        the kind and so cannot rewrite such a row. The administrator must still be able to switch it off (and
        back on) from the source page. Returns ``False`` when the source does not exist.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE qb_sources SET enabled = ?, updated_at = ? WHERE source_id = ?",
                (int(bool(enabled)), time.time(), source_id),
            )
            conn.commit()
        return cursor.rowcount > 0

    def upsert_batch(self, source_id: str, items: Sequence[dict[str, Any]], solutions: Sequence[dict[str, Any]]) -> None:
        """Insert or update items, their solutions and kp labels in one transaction, keyed by ``item_id``.

        Raises ``ValueError`` before writing anything when a row lacks a required key or carries an unknown enum
        value, or when a solution names an item that is neither in the batch nor already stored.
        """
        for row in items:
            self._validate_item(row)
        for row in solutions:
            self._validate_solution(row)
        now = time.time()
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM qb_sources WHERE source_id = ?", (source_id,)).fetchone():
                raise ValueError(f"unknown source: {source_id!r}")
            try:
                for row in items:
                    self._upsert_item(conn, source_id, row, now)
                for row in solutions:
                    self._upsert_solution(conn, source_id, row, now)
            except BaseException:
                conn.rollback()
                raise
            conn.commit()

    @staticmethod
    def _validate_item(row: dict[str, Any]) -> None:
        for key in _ITEM_REQUIRED:
            if row.get(key) in (None, ""):
                raise ValueError(f"item is missing required key {key!r}")
        _check_choice(row["qtype"], QTYPES, "qtype")
        _check_choice(row["verifiability"], VERIFIABILITY, "verifiability")
        if row.get("page_index") is not None:
            _page_index(row["page_index"], "page_index")
        if row.get("status") is not None:
            _check_choice(row["status"], ITEM_STATUSES, "item status")
        if row.get("kind") is not None:
            _check_choice(row["kind"], ITEM_KINDS, "item kind")
        if row.get("answer_status") is not None:
            _check_choice(row["answer_status"], ANSWER_STATUSES, "answer status")
        if row.get("practice_level") is not None:
            _check_choice(row["practice_level"], PRACTICE_LEVELS, "practice level")
        if row.get("practice_kind") is not None:
            _check_choice(row["practice_kind"], PRACTICE_KINDS, "practice kind")

    @staticmethod
    def _validate_solution(row: dict[str, Any]) -> None:
        for key in _SOLUTION_REQUIRED:
            if row.get(key) in (None, ""):
                raise ValueError(f"solution is missing required key {key!r}")
        _check_choice(row["origin"], SOLUTION_ORIGINS, "solution origin")
        if row.get("verification_status") is not None:
            _check_choice(row["verification_status"], VERIFICATION_STATUSES, "verification status")

    @staticmethod
    def _upsert_item(conn: sqlite3.Connection, source_id: str, row: dict[str, Any], now: float) -> None:
        number = str(row["number_label"])
        variant = str(row.get("variant") or "")
        item_id = item_id_for(source_id, number, variant)
        status = row.get("status")
        conn.execute(
            """
            INSERT INTO qb_items (
              item_id, item_id_version, source_id, variant, number_label, chapter_key, chapter_label, section,
              ordinal, stem, stem_translated, options_json, qtype, is_proof, verifiability, difficulty,
              answer_status, kind, status, document_key, source_digest, block_ids_json, page, page_index,
              practice_level, practice_kind, local_id, topic_key, lang, item_license, item_attribution,
              created_at, updated_at
            ) VALUES (
              :item_id, :version, :source_id, :variant, :number, :chapter_key, :chapter_label, :section,
              :ordinal, :stem, :stem_translated, :options, :qtype, :is_proof, :verifiability, :difficulty,
              :answer_status, :kind, :status, :document_key, :source_digest, :block_ids, :page, :page_index,
              :practice_level, :practice_kind, :local_id, :topic_key, :lang, :item_license, :item_attribution,
              :now, :now
            )
            ON CONFLICT(item_id) DO UPDATE SET
              chapter_key=excluded.chapter_key, chapter_label=excluded.chapter_label, section=excluded.section,
              ordinal=excluded.ordinal, stem=excluded.stem, stem_translated=excluded.stem_translated,
              options_json=excluded.options_json, qtype=excluded.qtype, is_proof=excluded.is_proof,
              verifiability=excluded.verifiability, difficulty=excluded.difficulty,
              answer_status=excluded.answer_status, kind=excluded.kind,
              status=CASE WHEN :status_given THEN excluded.status ELSE qb_items.status END,
              document_key=excluded.document_key, source_digest=excluded.source_digest,
              block_ids_json=excluded.block_ids_json, page=excluded.page,
              page_index=excluded.page_index,
              practice_level=COALESCE(excluded.practice_level, qb_items.practice_level),
              practice_kind=COALESCE(excluded.practice_kind, qb_items.practice_kind),
              local_id=excluded.local_id, topic_key=excluded.topic_key, lang=excluded.lang,
              item_license=excluded.item_license, item_attribution=excluded.item_attribution,
              updated_at=excluded.updated_at
            """,
            {
                "item_id": item_id,
                "version": ITEM_ID_VERSION,
                "source_id": source_id,
                "variant": variant,
                "number": number,
                "chapter_key": row.get("chapter_key", ""),
                "chapter_label": row.get("chapter_label", ""),
                "section": row.get("section", ""),
                "ordinal": int(row.get("ordinal", 0)),
                "stem": row["stem"],
                "stem_translated": row.get("stem_translated", ""),
                "options": _json(list(row.get("options") or [])),
                "qtype": row["qtype"],
                "is_proof": int(bool(row.get("is_proof", False))),
                "verifiability": row["verifiability"],
                "difficulty": row.get("difficulty"),
                "answer_status": row.get("answer_status") or "none",
                "kind": row.get("kind") or "exercise",
                "status": status or "draft",
                "status_given": int(status is not None),
                "document_key": row.get("document_key"),
                "source_digest": row.get("source_digest", ""),
                "block_ids": _json(list(row.get("block_ids") or [])),
                "page": row.get("page"),
                "page_index": row.get("page_index"),
                "practice_level": row.get("practice_level"),
                "practice_kind": row.get("practice_kind"),
                "local_id": str(row.get("local_id") or ""),
                "topic_key": str(row.get("topic_key") or ""),
                "lang": str(row.get("lang") or ""),
                "item_license": str(row.get("item_license") or ""),
                "item_attribution": str(row.get("item_attribution") or ""),
                "now": now,
            },
        )
        conn.execute("DELETE FROM qb_item_kps WHERE item_id = ? AND origin = 'import'", (item_id,))
        for label in dict.fromkeys(str(label) for label in row.get("kp_labels") or []):
            conn.execute("INSERT OR IGNORE INTO qb_item_kps (item_id, kp_label) VALUES (?, ?)", (item_id, label))

    @staticmethod
    def _upsert_solution(conn: sqlite3.Connection, source_id: str, row: dict[str, Any], now: float) -> None:
        item_id = item_id_for(source_id, str(row["number_label"]), str(row.get("variant") or ""))
        if not conn.execute("SELECT 1 FROM qb_items WHERE item_id = ?", (item_id,)).fetchone():
            raise ValueError(f"solution for unknown item {row['number_label']!r} in source {source_id!r}")
        origin = row["origin"]
        ref = str(row.get("solution_ref") or "")
        verification = row.get("verification_status")
        conn.execute(
            """
            INSERT INTO qb_solutions (
              solution_id, item_id, origin, solution_ref, text, final_answer, accepted_answers_json,
              verification_status, method, report, updated_at
            ) VALUES (
              :solution_id, :item_id, :origin, :ref, :text, :final, :accepted, :verification, :method, :report, :now
            )
            ON CONFLICT(solution_id) DO UPDATE SET
              text=excluded.text, final_answer=excluded.final_answer,
              accepted_answers_json=excluded.accepted_answers_json,
              verification_status=CASE WHEN :verification_given THEN excluded.verification_status
                                       ELSE qb_solutions.verification_status END,
              method=excluded.method, report=excluded.report, updated_at=excluded.updated_at
            """,
            {
                "solution_id": solution_id_for(item_id, origin, ref),
                "item_id": item_id,
                "origin": origin,
                "ref": ref,
                "text": row.get("text", ""),
                "final": row.get("final_answer", ""),
                "accepted": _json(list(row.get("accepted_answers") or [])),
                "verification": verification or "pending",
                "verification_given": int(verification is not None),
                "method": row.get("method", ""),
                "report": row.get("report", ""),
                "now": now,
            },
        )

    def mark_stale(
        self,
        document_key: str | None,
        new_digest: str,
        *,
        kb_name: str | None = None,
        source_id: str | None = None,
    ) -> None:
        """Active items parsed from a different digest become ``stale``. Nothing is deleted.

        ``document_key`` narrows to one book; a caller that already knows the source passes ``source_id``
        instead. ``kb_name`` narrows the change to sources bound to that knowledge base. At least one of
        ``document_key`` and ``source_id`` is required so a typo cannot mark the whole bank stale.
        """
        if document_key is None and source_id is None:
            raise ValueError("mark_stale needs a document_key or a source_id")
        where = ["status = 'active'", "source_digest != ?"]
        params: list[Any] = [new_digest]
        if document_key is not None:
            where.append("document_key = ?")
            params.append(document_key)
        if source_id is not None:
            where.append("source_id = ?")
            params.append(source_id)
        if kb_name is not None:
            where.append("source_id IN (SELECT source_id FROM qb_sources WHERE kb_name = ?)")
            params.append(kb_name)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE qb_items SET status = 'stale', updated_at = ? WHERE {' AND '.join(where)}",
                [time.time(), *params],
            )
            conn.commit()

    def set_chapter_spans(
        self,
        source_id: str,
        spans: dict[str, tuple[int, int]],
        *,
        origins: dict[str, str] | None = None,
        confidences: dict[str, float | None] | None = None,
    ) -> None:
        """Replace the chapter page spans of ``source_id`` (``{chapter_key: (start, end)}``, inclusive 0-based page
        indexes of the question document, read by the importer from the table of contents).

        ``origins`` / ``confidences`` name, per chapter, who entered the span and how sure an automatic detection
        was; an unlisted chapter is ``manual`` with no confidence.
        """
        rows = self._chapter_span_rows(source_id, spans, origins, confidences)
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM qb_sources WHERE source_id = ?", (source_id,)).fetchone():
                raise ValueError(f"unknown source: {source_id!r}")
            self._write_chapter_spans(conn, source_id, rows)
            conn.commit()

    def _chapter_span_rows(
        self,
        source_id: str,
        spans: dict[str, tuple[int, int]],
        origins: dict[str, str] | None,
        confidences: dict[str, float | None] | None,
    ) -> list[tuple[Any, ...]]:
        """Validated ``qb_chapter_spans`` rows, built before anything is written.

        A hand-entered span carries no confidence; a detected one with none recorded is stored as 0 (no evidence
        of certainty), so the administrator's review badge fires rather than reading as a confident detection.
        """
        origins = origins or {}
        confidences = confidences or {}
        rows: list[tuple[Any, ...]] = []
        for key, pair in spans.items():
            start, end = _page_index(pair[0], "page_index_start"), _page_index(pair[1], "page_index_end")
            if start > end:
                raise ValueError(f"chapter {key!r}: page_index_start must be <= page_index_end")
            if not str(key).strip():
                raise ValueError("chapter_key must not be blank")
            origin = _page_origin(origins.get(key, "manual"), "chapter page origin")
            confidence = _confidence(confidences.get(key), "confidence") if origin == "auto" else None
            if origin == "auto" and confidence is None:
                confidence = 0.0
            rows.append((source_id, str(key), start, end, origin, confidence))
        return rows

    @staticmethod
    def _write_chapter_spans(conn: sqlite3.Connection, source_id: str, rows: Sequence[tuple[Any, ...]]) -> None:
        """Replace one source's spans on an open connection, so the caller's transaction covers them too."""
        conn.execute("DELETE FROM qb_chapter_spans WHERE source_id = ?", (source_id,))
        conn.executemany(
            "INSERT INTO qb_chapter_spans "
            "(source_id, chapter_key, page_index_start, page_index_end, origin, confidence) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )

    def chapter_spans(self, source_ids: Sequence[str]) -> dict[tuple[str, str], tuple[int, int]]:
        """``{(source_id, chapter_key): (page_index_start, page_index_end)}`` of the given sources."""
        if not source_ids:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source_id, chapter_key, page_index_start, page_index_end FROM qb_chapter_spans "
                f"WHERE source_id IN ({_marks(source_ids)})",
                list(source_ids),
            ).fetchall()
        return {(r["source_id"], r["chapter_key"]): (r["page_index_start"], r["page_index_end"]) for r in rows}

    def chapter_spans_detail(self, source_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Every stored chapter span of the given sources, in book order, with its origin and confidence.

        The administrator's page-range form is the reader: it needs the chapter keys, the page indexes and who
        entered them, none of which reach a learner.
        The ids go to SQLite in batches: one bind variable per source would hit the statement's variable limit
        on a bank with a thousand sources, and the whole list would fail.
        """
        if not source_ids:
            return []
        rows: list[sqlite3.Row] = []
        with self._connect() as conn:
            for start in range(0, len(source_ids), _SQL_ID_BATCH):
                batch = list(source_ids[start : start + _SQL_ID_BATCH])
                rows += conn.execute(
                    "SELECT source_id, chapter_key, page_index_start, page_index_end, origin, confidence "
                    f"FROM qb_chapter_spans WHERE source_id IN ({_marks(batch)})",
                    batch,
                ).fetchall()
        out = [
            {
                "source_id": r["source_id"],
                "chapter_key": r["chapter_key"],
                "page_index_start": r["page_index_start"],
                "page_index_end": r["page_index_end"],
                "origin": r["origin"],
                "confidence": r["confidence"],
            }
            for r in rows
        ]
        out.sort(key=lambda span: (span["source_id"], natural_key(span["chapter_key"])))
        return out

    def replace_topics(self, source_id: str, topics: Sequence[dict[str, Any]]) -> None:
        """Replace the source's own topic tree. Keys must be unique; ``parent_key`` may point at any stored node."""
        rows: list[tuple[str, str, str, str | None, int]] = []
        seen: set[str] = set()
        for topic in topics:
            key = str(topic.get("key") or topic.get("topic_key") or "").strip()
            if not key:
                raise ValueError("a topic needs a key")
            if key in seen:
                raise ValueError(f"duplicate topic key: {key!r}")
            seen.add(key)
            parent = topic.get("parent_key")
            rows.append(
                (source_id, key, str(topic.get("label") or ""), None if parent in (None, "") else str(parent),
                 int(topic.get("ordinal") or 0))
            )
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM qb_sources WHERE source_id = ?", (source_id,)).fetchone():
                raise ValueError(f"unknown source: {source_id!r}")
            conn.execute("DELETE FROM qb_topics WHERE source_id = ?", (source_id,))
            conn.executemany(
                "INSERT INTO qb_topics (source_id, topic_key, label, parent_key, ordinal) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()

    def topics(self, source_id: str) -> list[dict[str, Any]]:
        """The source's topic tree in ``(ordinal, topic_key)`` order."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source_id, topic_key, label, parent_key, ordinal FROM qb_topics "
                "WHERE source_id = ? ORDER BY ordinal, topic_key",
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def replace_media(self, source_id: str, media: Sequence[dict[str, Any]]) -> None:
        """Replace every media row of ``source_id``. The files themselves are written by the importer."""
        now = time.time()
        rows: list[tuple[Any, ...]] = []
        for record in media:
            item_id = record.get("item_id")
            solution_id = record.get("solution_id")
            if (item_id is None) == (solution_id is None):
                raise ValueError("media must belong to exactly one item or one solution")
            rows.append(
                (
                    str(record["media_id"]),
                    source_id,
                    item_id,
                    solution_id,
                    str(record.get("mime") or ""),
                    str(record["path"]),
                    str(record.get("alt") or ""),
                    str(record.get("sha256") or ""),
                    now,
                )
            )
        with self._connect() as conn:
            if not conn.execute("SELECT 1 FROM qb_sources WHERE source_id = ?", (source_id,)).fetchone():
                raise ValueError(f"unknown source: {source_id!r}")
            try:
                conn.execute("DELETE FROM qb_media WHERE source_id = ?", (source_id,))
                conn.executemany(
                    "INSERT INTO qb_media "
                    "(media_id, source_id, item_id, solution_id, mime, path, alt, sha256, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            except BaseException:
                conn.rollback()
                raise
            conn.commit()

    def media(self, source_id: str) -> list[dict[str, Any]]:
        """Media rows of one source, without file bytes."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT media_id, source_id, item_id, solution_id, mime, path, alt, sha256 FROM qb_media "
                "WHERE source_id = ? ORDER BY path, media_id",
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def media_root(self) -> Path:
        """Directory that holds media bytes; ``qb_media.path`` is relative to it."""
        return self.path.parent / "media"

    def source_item_states(self, source_id: str) -> dict[str, dict[str, Any]]:
        """``{item_id: {local_id, number_label, source_digest, status}}`` for one source."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT item_id, local_id, number_label, source_digest, status FROM qb_items WHERE source_id = ?",
                (source_id,),
            ).fetchall()
        return {str(row["item_id"]): dict(row) for row in rows}

    def solution_documents(self) -> set[tuple[str, str]]:
        """``(kb_name, document_key)`` of every registered answer book (any source, enabled or not)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT solution_kb_name, solution_document_key FROM qb_sources "
                "WHERE solution_kb_name IS NOT NULL AND solution_document_key IS NOT NULL"
            ).fetchall()
        return {(str(r[0]), str(r[1])) for r in rows}

    # ---- reads (no answers) -------------------------------------------------------------------

    def importable_sources(self) -> list[dict[str, Any]]:
        """Enabled admin-maintained sources of a known kind that have at least one active item.

        A row whose ``kind`` was removed from ``SOURCE_KINDS`` (an old open-bank import) is not posable: it is
        skipped here, so every reader that selects through this method ignores it.
        """
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT s.* FROM qb_sources s
                WHERE s.enabled = 1
                  AND s.owner_user_id IS NULL
                  AND s.kind IN ({_marks(SOURCE_KINDS)})
                  AND EXISTS (SELECT 1 FROM qb_items i WHERE i.source_id = s.source_id AND i.status = 'active')
                ORDER BY s.source_id
                """,
                list(SOURCE_KINDS),
            ).fetchall()
        return [dict(row) for row in rows]

    def query_items(
        self,
        *,
        source_ids: Sequence[str],
        document_keys: Sequence[str] = (),
        chapter_prefixes: Sequence[str] = (),
        kp_labels: Sequence[str] = (),
        qtypes: Sequence[str] = (),
        difficulty: str | None = None,
        kinds: Sequence[str] = ("exercise",),
        gradable_only: bool = False,
        annotated_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Ranking and label columns only (item_id, source_id, source_kind, chapter_key, chapter_label, number_label,
        ordinal, document_key, kb_name) of the matching items.

        A chapter prefix matches the key itself and keys below it (``ch1`` and ``ch1.2``, not ``ch10``).
        """
        if not source_ids or not kinds:
            return []
        where = ["i.status = 'active'", f"i.source_id IN ({_marks(source_ids)})", f"i.kind IN ({_marks(kinds)})"]
        params: list[Any] = [*source_ids, *kinds]
        if document_keys:
            where.append(f"i.document_key IN ({_marks(document_keys)})")
            params.extend(document_keys)
        prefixes = [p for p in chapter_prefixes if p]
        if prefixes:
            where.append("(" + " OR ".join("i.chapter_key = ? OR substr(i.chapter_key, 1, ?) = ?" for _ in prefixes) + ")")
            for prefix in prefixes:
                params.extend([prefix, len(prefix) + 1, prefix + "."])
        if kp_labels:
            where.append(
                "EXISTS (SELECT 1 FROM qb_item_kps k WHERE k.item_id = i.item_id "
                f"AND k.kp_label IN ({_marks(kp_labels)}))"
            )
            params.extend(kp_labels)
        if qtypes:
            where.append(f"i.qtype IN ({_marks(qtypes)})")
            params.extend(qtypes)
        if difficulty is not None:
            where.append("(i.difficulty IS NULL OR i.difficulty = ?)")
            params.append(difficulty)
        if gradable_only:
            where.append("EXISTS (SELECT 1 FROM qb_item_gradable g WHERE g.item_id = i.item_id)")
        if annotated_only:
            where.append("i.practice_level IS NOT NULL AND i.practice_kind IS NOT NULL")
        sql = (
            "SELECT i.item_id, i.source_id, s.kind AS source_kind, i.chapter_key, i.chapter_label, i.number_label, i.ordinal, "
            "i.document_key, s.kb_name "
            "FROM qb_items i JOIN qb_sources s ON s.source_id = i.source_id WHERE " + " AND ".join(where)
        )
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    #: Chapters per ``item_ids_in_chapters`` query: two bindings each, well under SQLite's variable limit.
    CHAPTERS_PER_QUERY = 400

    def item_ids_in_chapters(self, chapters: Sequence[tuple[str, str]]) -> set[str]:
        """Item ids (any status or kind) of the given ``(document_key, chapter_key)`` chapters.

        The chapter key matches exactly: ``1`` does not cover ``1.2``,
        so one chapter never excludes a whole part of a book. Empty or partial pairs match nothing. Queried in
        chunks of ``CHAPTERS_PER_QUERY`` chapters."""
        pairs = sorted({(str(d), str(c)) for d, c in chapters if d and c})
        found: set[str] = set()
        with self._connect() as conn:
            for start in range(0, len(pairs), self.CHAPTERS_PER_QUERY):
                chunk = pairs[start : start + self.CHAPTERS_PER_QUERY]
                clause = " OR ".join("(document_key = ? AND chapter_key = ?)" for _ in chunk)
                params = [value for pair in chunk for value in pair]
                rows = conn.execute(f"SELECT item_id FROM qb_items WHERE {clause}", params).fetchall()  # nosec B608
                found.update(str(row[0]) for row in rows)
        return found

    def fetch_items(self, item_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Full item rows (no solution fields) with ``source_kind``, ``source_name``, ``kb_name`` and ``gradable``."""
        if not item_ids:
            return []
        sql = (
            "SELECT i.*, s.kind AS source_kind, s.name AS source_name, s.kb_name AS kb_name, "
            "s.attribution AS source_attribution, s.edition AS source_edition, "
            "(g.item_id IS NOT NULL) AS gradable "
            "FROM qb_items i JOIN qb_sources s ON s.source_id = i.source_id "
            "LEFT JOIN qb_item_gradable g ON g.item_id = i.item_id "
            f"WHERE i.item_id IN ({_marks(item_ids)})"
        )
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, list(item_ids)).fetchall()]

    def kp_labels_for(self, item_ids: Sequence[str]) -> dict[str, list[str]]:
        if not item_ids:
            return {}
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT item_id, kp_label FROM qb_item_kps WHERE item_id IN ({_marks(item_ids)}) ORDER BY kp_label",
                list(item_ids),
            ).fetchall()
        out: dict[str, list[str]] = {item_id: [] for item_id in item_ids}
        for row in rows:
            out[row["item_id"]].append(row["kp_label"])
        return out

    # ---- admin reads --------------------------------------------------------------------------

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM qb_sources WHERE source_id = ?", (source_id,)).fetchone()
        return dict(row) if row else None

    def list_sources(self) -> list[dict[str, Any]]:
        """Every source with its item count (all statuses except retired), active item count, scorable count and
        the number of distinct chapters its items name.

        ``gradable_count`` follows ``source_stats``' ``gradable``: active items in the ``qb_item_gradable`` view.
        ``chapter_count`` lets the administrator list say whether every chapter already has a page span.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*,
                  (SELECT COUNT(*) FROM qb_items i WHERE i.source_id = s.source_id AND i.status != 'retired') AS item_count,
                  (SELECT COUNT(*) FROM qb_items i WHERE i.source_id = s.source_id AND i.status = 'active') AS active_count,
                  (SELECT COUNT(*) FROM qb_item_gradable g JOIN qb_items i ON i.item_id = g.item_id
                     WHERE i.source_id = s.source_id AND i.status = 'active') AS gradable_count,
                  (SELECT COUNT(DISTINCT i.chapter_key) FROM qb_items i
                     WHERE i.source_id = s.source_id AND i.status != 'retired' AND i.chapter_key != '') AS chapter_count
                FROM qb_sources s ORDER BY s.created_at, s.source_id
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def source_stats(self, source_id: str) -> dict[str, Any]:
        """Aggregates over the non-retired items of one source. Counts only: no stems, no answers.

        ``with_usable_solution`` counts items with an official or verified solution; ``with_any_solution`` also
        counts pending (for example AI-generated) ones. Both leave out failed solutions. ``gradable`` counts only
        active items, the ones a learner could actually be served.
        """
        with self._connect() as conn:
            chapters = conn.execute(
                "SELECT chapter_key, MAX(chapter_label) AS chapter_label, COUNT(*) AS count FROM qb_items "
                "WHERE source_id = ? AND status != 'retired' GROUP BY chapter_key",
                (source_id,),
            ).fetchall()
            by_status = conn.execute(
                "SELECT status, COUNT(*) AS n FROM qb_items WHERE source_id = ? GROUP BY status", (source_id,)
            ).fetchall()
            by_verifiability = conn.execute(
                "SELECT verifiability, COUNT(*) AS n FROM qb_items WHERE source_id = ? AND status != 'retired' "
                "GROUP BY verifiability",
                (source_id,),
            ).fetchall()
            with_any = conn.execute(
                "SELECT COUNT(*) FROM qb_items i WHERE i.source_id = ? AND i.status != 'retired' AND EXISTS ("
                "SELECT 1 FROM qb_solutions s WHERE s.item_id = i.item_id AND s.verification_status != 'failed')",
                (source_id,),
            ).fetchone()[0]
            with_usable = conn.execute(
                "SELECT COUNT(*) FROM qb_items i WHERE i.source_id = ? AND i.status != 'retired' AND EXISTS ("
                "SELECT 1 FROM qb_solutions s WHERE s.item_id = i.item_id AND s.verification_status != 'failed' "
                "AND (s.origin = 'official' OR s.verification_status = 'verified'))",
                (source_id,),
            ).fetchone()[0]
            gradable = conn.execute(
                "SELECT COUNT(*) FROM qb_item_gradable g JOIN qb_items i ON i.item_id = g.item_id "
                "WHERE i.source_id = ? AND i.status = 'active'",
                (source_id,),
            ).fetchone()[0]
            verification = conn.execute(
                "SELECT s.verification_status, COUNT(*) AS n FROM qb_solutions s JOIN qb_items i ON i.item_id = s.item_id "
                "WHERE i.source_id = ? AND i.status != 'retired' GROUP BY s.verification_status",
                (source_id,),
            ).fetchall()
        statuses = {s: 0 for s in ITEM_STATUSES}
        statuses.update({row["status"]: row["n"] for row in by_status})
        total = sum(n for status, n in statuses.items() if status != "retired")
        verifiab = {v: 0 for v in VERIFIABILITY}
        verifiab.update({row["verifiability"]: row["n"] for row in by_verifiability})
        verif = {v: 0 for v in VERIFICATION_STATUSES}
        verif.update({row["verification_status"]: row["n"] for row in verification})
        # Natural key sort so "ch2" comes before "ch10" whatever the import order was.
        ordered = sorted(chapters, key=lambda r: natural_key(r["chapter_key"]))
        return {
            "source_id": source_id,
            "total": total,
            "by_status": statuses,
            "stale_count": statuses["stale"],
            "chapters": [
                {"chapter_key": r["chapter_key"], "chapter_label": r["chapter_label"], "count": r["count"]}
                for r in ordered
            ],
            "with_usable_solution": with_usable,
            "usable_solution_share": (with_usable / total) if total else 0.0,
            "with_any_solution": with_any,
            "any_solution_share": (with_any / total) if total else 0.0,
            "gradable": gradable,
            "verifiability": verifiab,
            "verification": verif,
        }

    def list_items_admin(
        self, source_id: str, *, chapter_key: str | None = None, limit: int = 50, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        """Non-retired items of a source in book order, for the admin preview (no solution fields), and the total."""
        where = "i.source_id = ? AND i.status != 'retired'"
        params: list[Any] = [source_id]
        if chapter_key is not None:
            where += " AND i.chapter_key = ?"
            params.append(chapter_key)
        with self._connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM qb_items i WHERE {where}", params).fetchone()[0]
            keys = [r[0] for r in conn.execute("SELECT DISTINCT chapter_key FROM qb_items i WHERE " + where, params)]
            ranked = sorted(keys, key=natural_key)
            order = "CASE i.chapter_key " + " ".join("WHEN ? THEN ?" for _ in ranked) + " ELSE 0 END" if ranked else "0"
            order_params = [x for rank, key in enumerate(ranked) for x in (key, rank)]
            rows = conn.execute(
                "SELECT i.*, (g.item_id IS NOT NULL) AS gradable FROM qb_items i "
                "LEFT JOIN qb_item_gradable g ON g.item_id = i.item_id "
                f"WHERE {where} "
                f"ORDER BY {order}, i.ordinal, i.item_id LIMIT ? OFFSET ?",
                [*params, *order_params, int(limit), int(offset)],
            ).fetchall()
        return [dict(row) for row in rows], total

    def get_item_admin(self, item_id: str) -> dict[str, Any] | None:
        """One item with every solution row, for the admin preview. Never reachable from a learner route.

        Retired items are returned too (status ``retired``): the admin can still open one by id, and the preview
        marks it.
        """
        items = self.fetch_items([item_id])
        if not items:
            return None
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT origin, solution_ref, text, final_answer, accepted_answers_json, verification_status, method, "
                "report FROM qb_solutions WHERE item_id = ? ORDER BY origin, solution_ref",
                (item_id,),
            ).fetchall()
        solutions = []
        for r in rows:
            d = dict(r)
            d["accepted_answers"] = json.loads(d.pop("accepted_answers_json") or "[]")
            solutions.append(d)
        return {**items[0], "kp_labels": self.kp_labels_for([item_id]).get(item_id, []), "solutions": solutions}

    # ---- reads (server side only) -------------------------------------------------------------

    def get_solution(self, item_id: str) -> dict[str, Any] | None:
        """The solution to use for ``item_id``, or ``None``. Server-side only: never return this to a client.

        Failed solutions are never returned. A solution that is a grading basis (official, or verified; the same
        rule as the ``qb_item_gradable`` view) comes before one that is not, then official before other origins,
        then verified before pending.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM qb_solutions WHERE item_id = ? AND verification_status != 'failed'", (item_id,)
            ).fetchall()
        if not rows:
            return None
        best = min(
            rows,
            key=lambda r: (
                0 if r["origin"] == "official" or r["verification_status"] == "verified" else 1,
                _ORIGIN_PREFERENCE.get(r["origin"], 9),
                0 if r["verification_status"] == "verified" else 1,
                r["solution_ref"],
            ),
        )
        return {
            "item_id": best["item_id"],
            "origin": best["origin"],
            "solution_ref": best["solution_ref"],
            "text": best["text"],
            "final_answer": best["final_answer"],
            "accepted_answers": json.loads(best["accepted_answers_json"] or "[]"),
            "verification_status": best["verification_status"],
            "method": best["method"],
        }

    # ---- the exercise index (written by ExerciseIndexBuilder, read by the picker) ------------

    def exercise_target(self, source_id: str) -> dict[str, Any] | None:
        """What the index builder needs about one source, whatever its enabled state."""
        source = self.get_source(source_id)
        if source is None:
            return None
        return {
            "source_id": str(source["source_id"]),
            "kind": str(source.get("kind") or "textbook"),
            "kb_name": str(source.get("kb_name") or ""),
            "document_key": str(source.get("document_key") or ""),
            "solution_kb_name": str(source.get("solution_kb_name") or ""),
            "solution_document_key": str(source.get("solution_document_key") or ""),
            "answer_page_index_ranges": page_ranges_of(source),
            "exercises_include_answers": bool(source.get("exercises_include_answers")),
        }

    def exercise_rules(self, rules_key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT rules_json FROM qb_exercise_rules WHERE rules_key = ?", (rules_key,)).fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row["rules_json"])
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def put_exercise_rules(
        self, rules_key: str, *, kb_name: str, document_key: str, fingerprint: str, rules: dict[str, Any]
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO qb_exercise_rules (rules_key, kb_name, document_key, fingerprint, rules_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(rules_key) DO UPDATE SET rules_json = excluded.rules_json, "
                "created_at = excluded.created_at",
                (rules_key, kb_name, document_key, fingerprint, _json(rules), time.time()),
            )
            conn.commit()

    def claim_exercise_build(
        self, source_id: str, *, owner: str, config_hash: str, stale_after: float
    ) -> bool:
        """Mark *source_id* as being built by *owner*, unless another owner's build is running and not yet stale.

        One write transaction (``BEGIN IMMEDIATE``) decides, so two worker processes cannot both claim a source.
        """
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT status, build_owner, updated_at FROM qb_exercise_index WHERE source_id = ?", (source_id,)
            ).fetchone()
            if (
                row is not None
                and row["status"] == "building"
                and str(row["build_owner"] or "") not in ("", owner)
                and now - float(row["updated_at"] or 0) < float(stale_after)
            ):
                conn.rollback()
                return False
            conn.execute(
                "INSERT INTO qb_exercise_index (source_id, status, config_hash, build_owner, updated_at) "
                "VALUES (?, 'building', ?, ?, ?) ON CONFLICT(source_id) DO UPDATE SET status = 'building', "
                "config_hash = excluded.config_hash, build_owner = excluded.build_owner, updated_at = excluded.updated_at",
                (source_id, config_hash, owner, now),
            )
            conn.commit()
        return True

    def replace_exercise_index(
        self,
        source_id: str,
        *,
        header: dict[str, Any],
        chapters: Sequence[dict[str, Any]],
        problems: Sequence[dict[str, Any]],
        owner: str | None = None,
    ) -> bool:
        """Replace one source's whole index in one transaction: a reader sees the old index or the new one.

        With *owner*, the write happens only while *owner* still holds the build claim: a build that was taken over
        as stale and finishes late must not overwrite the newer one. ``False`` when it was refused.
        """
        now = time.time()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if owner is not None:
                row = conn.execute(
                    "SELECT build_owner FROM qb_exercise_index WHERE source_id = ?", (source_id,)
                ).fetchone()
                if row is None or str(row["build_owner"] or "") != owner:
                    conn.rollback()
                    return False
            conn.execute("DELETE FROM qb_exercise_problems WHERE source_id = ?", (source_id,))
            conn.execute("DELETE FROM qb_exercise_chapters WHERE source_id = ?", (source_id,))
            conn.execute(
                "INSERT INTO qb_exercise_index (source_id, status, config_hash, fingerprint, answer_fingerprint, "
                "rules_key, summary_json, error, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(source_id) DO UPDATE SET status = excluded.status, config_hash = excluded.config_hash, "
                "fingerprint = excluded.fingerprint, answer_fingerprint = excluded.answer_fingerprint, "
                "rules_key = excluded.rules_key, summary_json = excluded.summary_json, error = excluded.error, "
                "build_owner = '', updated_at = excluded.updated_at",
                (
                    source_id,
                    header["status"],
                    header.get("config_hash", ""),
                    header.get("fingerprint", ""),
                    header.get("answer_fingerprint", ""),
                    header.get("rules_key", ""),
                    _json(header.get("summary") or {}),
                    header.get("error", ""),
                    now,
                ),
            )
            conn.executemany(
                "INSERT INTO qb_exercise_chapters (source_id, chapter_key, title, ordinal, page_start, page_end, "
                "status, problem_count, answer_count, issues_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        source_id,
                        c["chapter_key"],
                        c.get("title", ""),
                        int(c.get("ordinal", 0)),
                        int(c["page_start"]),
                        int(c["page_end"]),
                        c["status"],
                        int(c.get("problem_count", 0)),
                        int(c.get("answer_count", 0)),
                        _json(c.get("issues") or []),
                    )
                    for c in chapters
                ],
            )
            conn.executemany(
                "INSERT INTO qb_exercise_problems (source_id, chapter_key, ordinal, number, block, page_start, "
                "page_end, chunk_ids_json, stem, answer, answer_page, level, difficulty_source, posable) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        source_id,
                        p["chapter_key"],
                        int(p["ordinal"]),
                        str(p["number"]),
                        int(p.get("block", 1)),
                        int(p["page_start"]),
                        int(p["page_end"]),
                        _json(list(p.get("chunk_ids") or [])),
                        str(p["stem"]),
                        str(p.get("answer") or ""),
                        p.get("answer_page"),
                        p.get("level"),
                        str(p.get("difficulty_source") or ""),
                        1 if p.get("posable", True) else 0,
                    )
                    for p in problems
                ],
            )
            conn.commit()
        return True

    @staticmethod
    def _index_header(row: Any) -> dict[str, Any]:
        try:
            summary = json.loads(row["summary_json"] or "{}")
        except ValueError:
            summary = {}
        return {
            "source_id": str(row["source_id"]),
            "status": str(row["status"]),
            "config_hash": str(row["config_hash"] or ""),
            "fingerprint": str(row["fingerprint"] or ""),
            "answer_fingerprint": str(row["answer_fingerprint"] or ""),
            "rules_key": str(row["rules_key"] or ""),
            "summary": summary if isinstance(summary, dict) else {},
            "error": str(row["error"] or ""),
            "updated_at": row["updated_at"],
        }

    def exercise_index_header(self, source_id: str) -> dict[str, Any] | None:
        return self.exercise_index_headers([source_id]).get(source_id)

    def exercise_index_headers(self, source_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """``{source_id: header}`` for the sources that have an index (the admin list's status summary)."""
        ids = [str(value) for value in source_ids]
        out: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            for start in range(0, len(ids), _SQL_ID_BATCH):
                batch = ids[start : start + _SQL_ID_BATCH]
                for row in conn.execute(
                    f"SELECT * FROM qb_exercise_index WHERE source_id IN ({_marks(batch)})", batch
                ):
                    out[str(row["source_id"])] = {**self._index_header(row), "needs_review_titles": []}
                for row in conn.execute(
                    "SELECT source_id, title FROM qb_exercise_chapters WHERE status = 'needs_review' "
                    f"AND source_id IN ({_marks(batch)}) ORDER BY source_id, ordinal",
                    batch,
                ):
                    entry = out.get(str(row["source_id"]))
                    if entry is not None:
                        entry["needs_review_titles"].append(str(row["title"] or ""))
        return out

    @staticmethod
    def _read_only(path: Path) -> sqlite3.Connection | None:
        """A read-only connection to an existing bank that has the exercise-index tables, else ``None``."""
        if not Path(path).is_file():
            return None
        conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        present = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'qb_exercise_%'")
        }
        if not {"qb_exercise_index", "qb_exercise_chapters", "qb_exercise_problems"} <= present:
            conn.close()
            return None
        return conn

    @classmethod
    def read_exercise_index(cls, path: Path, source_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Read-only: ``{source_id: {**header, "chapters": [...]}}`` for the picker (no stems, no answers)."""
        ids = [str(value) for value in source_ids]
        conn = cls._read_only(path)
        if conn is None or not ids:
            if conn is not None:
                conn.close()
            return {}
        out: dict[str, dict[str, Any]] = {}
        try:
            for start in range(0, len(ids), _SQL_ID_BATCH):
                batch = ids[start : start + _SQL_ID_BATCH]
                for row in conn.execute(f"SELECT * FROM qb_exercise_index WHERE source_id IN ({_marks(batch)})", batch):
                    out[str(row["source_id"])] = {**cls._index_header(row), "chapters": []}
                for row in conn.execute(
                    "SELECT source_id, chapter_key, title, ordinal, page_start, page_end, status, problem_count, "
                    f"answer_count FROM qb_exercise_chapters WHERE source_id IN ({_marks(batch)}) "
                    "ORDER BY source_id, ordinal",
                    batch,
                ):
                    entry = out.get(str(row["source_id"]))
                    if entry is not None:
                        entry["chapters"].append({key: row[key] for key in row.keys() if key != "source_id"})
        finally:
            conn.close()
        return out

    @classmethod
    def read_exercise_problems(cls, path: Path, source_id: str, chapter_key: str) -> list[dict[str, Any]]:
        """Read-only: one cached chapter's problems in book order, answers included (server-side only)."""
        conn = cls._read_only(path)
        if conn is None:
            return []
        try:
            rows = conn.execute(
                "SELECT * FROM qb_exercise_problems WHERE source_id = ? AND chapter_key = ? ORDER BY ordinal",
                (source_id, chapter_key),
            ).fetchall()
        finally:
            conn.close()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = {key: row[key] for key in row.keys()}
            try:
                item["chunk_ids"] = json.loads(item.pop("chunk_ids_json") or "[]")
            except ValueError:
                item["chunk_ids"] = []
            item["posable"] = bool(item["posable"])
            out.append(item)
        return out
