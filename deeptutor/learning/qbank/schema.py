"""SQLite schema for the question bank, migration ``qb_schema_v1`` (idempotent).

Closed sets (status, verifiability, answer_status, verification_status, display_mode) carry CHECK constraints;
extensible vocabularies (source kind, item kind, qtype, solution origin) are validated in Python by the store so a
new value needs no migration. Columns added after ``qb_schema_v1`` are listed in ``ADDED_COLUMNS`` and added in place
by ``ensure_schema`` (existing rows take the column default). The add-only rule has one explicit exception:
``DROPPED_COLUMNS`` removes a legacy column in place. The drop is best effort: a schema object that still names the
column, or a SQLite older than 3.35 without ``DROP COLUMN``, leaves the (unused) column in place instead of failing
the migration. A successful drop is irreversible: the stored values are gone, and a build that still reads the
column needs it re-added by hand (see ``DROPPED_COLUMNS``). Tables: ``qb_sources`` (provenance),
``qb_items`` (the questions), ``qb_solutions`` (server-side only),
``qb_item_kps`` (knowledge-point labels), ``qb_chapter_spans`` (chapter page spans), ``qb_topics`` (a source's own
topic tree), ``qb_media`` (images and other files kept outside SQLite), ``qb_meta`` (the migration marker), the exercise
index (``qb_exercise_rules``, ``qb_exercise_index``, ``qb_exercise_chapters``, ``qb_exercise_problems``) and the
view ``qb_item_gradable``.

The optional source/item metadata columns added by earlier releases stay in ``ADDED_COLUMNS`` so existing databases
keep working; new sources come only from deployer-registered books.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import re
import sqlite3
import warnings

MIGRATION_MARKER = "qb_schema_v1"

SOURCE_KINDS = ("textbook", "companion", "third_party", "final_exam", "postgrad_exam", "workbook")
DISPLAY_MODES = ("original", "translated", "bilingual")
QTYPES = ("choice", "fill", "calculation", "short", "essay", "proof", "synthesis", "design")
ITEM_STATUSES = ("draft", "active", "stale", "retired")
ITEM_KINDS = ("exercise", "example")
#: Optional practice annotations imported with an item; values follow the existing tutor vocabulary.
PRACTICE_LEVELS = ("verify", "variant", "proof_or_counterexample", "integrated")
PRACTICE_KINDS = ("case", "predict_compare", "measure_compare", "standard")
VERIFIABILITY = ("V1", "V2", "V3")
ANSWER_STATUSES = ("official", "in_book", "none")
SOLUTION_ORIGINS = ("official", "in_book", "companion", "third_party", "ai_generated")
VERIFICATION_STATUSES = ("pending", "verified", "failed")
#: Who entered a page range: the importer's automatic detection, or the administrator.
PAGE_RANGE_ORIGINS = ("auto", "manual")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


_DDL = f"""
CREATE TABLE IF NOT EXISTS qb_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS qb_sources (
  source_id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  subject TEXT NOT NULL DEFAULT '',
  kb_name TEXT,
  document_key TEXT,
  solution_kb_name TEXT,
  solution_document_key TEXT,
  answer_page_index_ranges_json TEXT NOT NULL DEFAULT '[]',
  answer_page_origin TEXT NOT NULL DEFAULT 'manual' CHECK (answer_page_origin IN ('auto', 'manual')),
  answer_page_confidence REAL,
  printed_page_one_index INTEGER,
  edition TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  adapter TEXT NOT NULL DEFAULT '',
  license TEXT NOT NULL DEFAULT '',
  attribution TEXT NOT NULL DEFAULT '',
  exercises_include_answers INTEGER NOT NULL DEFAULT 0,
  display_mode TEXT NOT NULL DEFAULT 'original' CHECK (display_mode IN ({_in(DISPLAY_MODES)})),
  enabled INTEGER NOT NULL DEFAULT 0,
  owner_user_id TEXT,
  import_status TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS qb_items (
  item_id TEXT PRIMARY KEY,
  item_id_version INTEGER NOT NULL DEFAULT 1,
  source_id TEXT NOT NULL REFERENCES qb_sources(source_id),
  variant TEXT NOT NULL DEFAULT '',
  number_label TEXT NOT NULL,
  chapter_key TEXT NOT NULL DEFAULT '',
  chapter_label TEXT NOT NULL DEFAULT '',
  section TEXT NOT NULL DEFAULT '',
  ordinal INTEGER NOT NULL DEFAULT 0,
  stem TEXT NOT NULL,
  stem_translated TEXT NOT NULL DEFAULT '',
  options_json TEXT NOT NULL DEFAULT '[]',
  qtype TEXT NOT NULL,
  is_proof INTEGER NOT NULL DEFAULT 0,
  verifiability TEXT NOT NULL CHECK (verifiability IN ({_in(VERIFIABILITY)})),
  difficulty TEXT,
  answer_status TEXT NOT NULL DEFAULT 'none' CHECK (answer_status IN ({_in(ANSWER_STATUSES)})),
  kind TEXT NOT NULL DEFAULT 'exercise',
  status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ({_in(ITEM_STATUSES)})),
  document_key TEXT,
  source_digest TEXT NOT NULL DEFAULT '',
  block_ids_json TEXT NOT NULL DEFAULT '[]',
  page INTEGER,
  page_index INTEGER,
  practice_level TEXT CHECK (practice_level IS NULL OR practice_level IN ({_in(PRACTICE_LEVELS)})),
  practice_kind TEXT CHECK (practice_kind IS NULL OR practice_kind IN ({_in(PRACTICE_KINDS)})),
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qb_items_source ON qb_items(source_id, status);
CREATE INDEX IF NOT EXISTS idx_qb_items_document ON qb_items(document_key, status);
CREATE INDEX IF NOT EXISTS idx_qb_items_chapter ON qb_items(chapter_key, ordinal);

CREATE TABLE IF NOT EXISTS qb_solutions (
  solution_id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES qb_items(item_id),
  origin TEXT NOT NULL,
  solution_ref TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  final_answer TEXT NOT NULL DEFAULT '',
  accepted_answers_json TEXT NOT NULL DEFAULT '[]',
  verification_status TEXT NOT NULL DEFAULT 'pending' CHECK (verification_status IN ({_in(VERIFICATION_STATUSES)})),
  method TEXT NOT NULL DEFAULT '',
  report TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL,
  UNIQUE (item_id, origin, solution_ref)
);

CREATE TABLE IF NOT EXISTS qb_item_kps (
  item_id TEXT NOT NULL REFERENCES qb_items(item_id),
  kp_label TEXT NOT NULL,
  origin TEXT NOT NULL DEFAULT 'import',
  confidence REAL,
  PRIMARY KEY (item_id, kp_label)
);
CREATE INDEX IF NOT EXISTS idx_qb_item_kps_label ON qb_item_kps(kp_label);

-- Page span of one chapter in the question document (0-based physical page indexes, inclusive), as the importer
-- read it from the book's table of contents or structure. A chapter without a row has no known span.
CREATE TABLE IF NOT EXISTS qb_chapter_spans (
  source_id TEXT NOT NULL REFERENCES qb_sources(source_id),
  chapter_key TEXT NOT NULL,
  page_index_start INTEGER NOT NULL,
  page_index_end INTEGER NOT NULL,
  origin TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('auto', 'manual')),
  confidence REAL,
  PRIMARY KEY (source_id, chapter_key)
);

-- A source's own topic hierarchy (book -> chapter -> section, or any depth). ``topic_key`` is stable inside one
-- source; ``parent_key`` is NULL for the root. Items point at a node with ``qb_items.topic_key``.
CREATE TABLE IF NOT EXISTS qb_topics (
  source_id TEXT NOT NULL REFERENCES qb_sources(source_id),
  topic_key TEXT NOT NULL,
  label TEXT NOT NULL,
  parent_key TEXT,
  ordinal INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (source_id, topic_key)
);
CREATE INDEX IF NOT EXISTS idx_qb_topics_parent ON qb_topics(source_id, parent_key, ordinal);

-- Media belongs to exactly one item or one solution. The bytes live in ``<question_bank>/media``; only the relative
-- path, MIME type, alt text and SHA-256 are stored here.
CREATE TABLE IF NOT EXISTS qb_media (
  media_id TEXT PRIMARY KEY,
  source_id TEXT NOT NULL REFERENCES qb_sources(source_id),
  item_id TEXT REFERENCES qb_items(item_id),
  solution_id TEXT REFERENCES qb_solutions(solution_id),
  mime TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL,
  alt TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  CHECK ((item_id IS NULL) != (solution_id IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_qb_media_source ON qb_media(source_id);
CREATE INDEX IF NOT EXISTS idx_qb_media_item ON qb_media(item_id);
CREATE INDEX IF NOT EXISTS idx_qb_media_solution ON qb_media(solution_id);

-- Exercise index. Rules a model wrote for one book's OCR version (``rules_key`` hashes the book, its OCR
-- fingerprint and where its answers are), so two sources on the same book share them.
CREATE TABLE IF NOT EXISTS qb_exercise_rules (
  rules_key TEXT PRIMARY KEY,
  kb_name TEXT NOT NULL,
  document_key TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  rules_json TEXT NOT NULL,
  created_at REAL NOT NULL
);

-- One source's extraction state. ``config_hash`` / ``fingerprint`` / ``answer_fingerprint`` say what it was built
-- from; any difference from the source's current values means stale (never posed).
CREATE TABLE IF NOT EXISTS qb_exercise_index (
  source_id TEXT PRIMARY KEY REFERENCES qb_sources(source_id),
  status TEXT NOT NULL CHECK (status IN ('building', 'ready', 'failed')),
  config_hash TEXT NOT NULL DEFAULT '',
  fingerprint TEXT NOT NULL DEFAULT '',
  answer_fingerprint TEXT NOT NULL DEFAULT '',
  rules_key TEXT NOT NULL DEFAULT '',
  build_owner TEXT NOT NULL DEFAULT '',
  summary_json TEXT NOT NULL DEFAULT '{{}}',
  error TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL
);

-- Every unit of the source's chapter tree (0-based inclusive pages) with its self-check outcome.
CREATE TABLE IF NOT EXISTS qb_exercise_chapters (
  source_id TEXT NOT NULL REFERENCES qb_sources(source_id),
  chapter_key TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  ordinal INTEGER NOT NULL DEFAULT 0,
  page_start INTEGER NOT NULL,
  page_end INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('ok', 'needs_review', 'no_exercises')),
  problem_count INTEGER NOT NULL DEFAULT 0,
  answer_count INTEGER NOT NULL DEFAULT 0,
  issues_json TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY (source_id, chapter_key)
);

-- The problems of the source's ``ok`` chapters: number, pages, index chunk ids, the stem and the matched answer
-- (server-side only), and the chapter-wide difficulty label.
CREATE TABLE IF NOT EXISTS qb_exercise_problems (
  source_id TEXT NOT NULL REFERENCES qb_sources(source_id),
  chapter_key TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  number TEXT NOT NULL,
  block INTEGER NOT NULL DEFAULT 1,
  page_start INTEGER NOT NULL,
  page_end INTEGER NOT NULL,
  chunk_ids_json TEXT NOT NULL DEFAULT '[]',
  stem TEXT NOT NULL,
  answer TEXT NOT NULL DEFAULT '',
  answer_page INTEGER,
  level INTEGER,
  difficulty_source TEXT NOT NULL DEFAULT '',
  posable INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (source_id, chapter_key, ordinal)
);

-- V1 only; V2 and V3 are practice-only in this stage. A solution is a grading basis when it is official or verified
-- and has not failed verification.
CREATE VIEW IF NOT EXISTS qb_item_gradable AS
SELECT i.item_id AS item_id
FROM qb_items i
WHERE i.verifiability = 'V1'
  AND EXISTS (
    SELECT 1 FROM qb_solutions s
    WHERE s.item_id = i.item_id
      AND s.verification_status != 'failed'
      AND (s.origin = 'official' OR s.verification_status = 'verified')
  );
"""


#: Columns added after the first release, as ``(table, column, definition)``. ``ensure_schema`` adds any that an
#: older database lacks; a fresh database already has them from ``_DDL``.
#:
#: ``qb_sources.solution_kb_name`` / ``solution_document_key``: the book that holds the source's solutions when it is
#: not the question book itself (for example a textbook and its separate solutions manual). Both NULL means the
#: solutions, if any, are in the question book (``kb_name`` / ``document_key``). An importer reads questions from
#: the question book and solutions from this book when it is set.
#:
#: ``qb_sources.answer_page_index_ranges_json``: JSON list of ``[start, end]`` (inclusive, 0-based physical page
#: indexes of the question document, the ``page_index`` of the OCR run) that hold answers inside the question book
#: (for example the answer section at the back). Edited by the administrator; empty by default.
#:
#: ``qb_sources.answer_page_origin`` / ``answer_page_confidence``: who entered those answer pages (``auto`` when the
#: importer detected them, ``manual`` otherwise) and the detection's confidence in 0..1 (NULL when manual).
#:
#: ``qb_sources.printed_page_one_index``: the 0-based page index of the PDF page that carries printed page 1, so the
#: administrator's form can show printed page numbers beside PDF page numbers. NULL means the offset is unknown.
#:
#: ``qb_chapter_spans.origin`` / ``confidence``: the same origin and confidence as the answer pages, per chapter.
#:
#: ``qb_items.page_index``: 0-based physical page index of the item in its document (same basis as the retrieval
#: chunks' ``page_index``); ``page`` keeps whatever page number the importer recorded.
#:
#: ``qb_items.practice_level`` / ``practice_kind``: optional practice annotations, NULL until labelled.
#:
#: ``qb_sources.exercises_include_answers``: 1 when the question book also prints its own answers (the book
#: picker then looks for an answer inside this book, in its answer pages when they are registered). 0 by default.
#:
#: Legacy optional metadata columns. They stay so an existing database keeps its rows and readers keep working
#: (the licence is plain metadata, never a gate).
#:
#: ``qb_sources.license_url`` / ``lang`` / ``adapter_version`` / ``fetched_at``: the licence URL the adapter read
#: from the source, language, adapter version and fetch time.
#:
#: ``qb_items.local_id`` / ``topic_key`` / ``lang`` / ``item_license`` / ``item_attribution``: the source's own
#: stable id, the ``qb_topics`` node it belongs to, language, and per-item licence/credit overrides (empty means the
#: source's values apply). ``item_id`` still comes from ``item_id_for(source_id, number_label, variant)``.
ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("qb_sources", "solution_kb_name", "TEXT"),
    ("qb_sources", "solution_document_key", "TEXT"),
    ("qb_sources", "answer_page_index_ranges_json", "TEXT NOT NULL DEFAULT '[]'"),
    ("qb_sources", "answer_page_origin", "TEXT NOT NULL DEFAULT 'manual' CHECK (answer_page_origin IN ('auto', 'manual'))"),
    ("qb_sources", "answer_page_confidence", "REAL"),
    ("qb_sources", "printed_page_one_index", "INTEGER"),
    ("qb_chapter_spans", "origin", "TEXT NOT NULL DEFAULT 'manual' CHECK (origin IN ('auto', 'manual'))"),
    ("qb_chapter_spans", "confidence", "REAL"),
    ("qb_sources", "license_url", "TEXT NOT NULL DEFAULT ''"),
    ("qb_sources", "lang", "TEXT NOT NULL DEFAULT ''"),
    ("qb_sources", "adapter_version", "TEXT NOT NULL DEFAULT ''"),
    ("qb_sources", "fetched_at", "REAL"),
    ("qb_sources", "exercises_include_answers", "INTEGER NOT NULL DEFAULT 0"),
    ("qb_items", "page_index", "INTEGER"),
    ("qb_items", "practice_level", f"TEXT CHECK (practice_level IS NULL OR practice_level IN ({_in(PRACTICE_LEVELS)}))"),
    ("qb_items", "practice_kind", f"TEXT CHECK (practice_kind IS NULL OR practice_kind IN ({_in(PRACTICE_KINDS)}))"),
    ("qb_items", "local_id", "TEXT NOT NULL DEFAULT ''"),
    ("qb_items", "topic_key", "TEXT NOT NULL DEFAULT ''"),
    ("qb_items", "lang", "TEXT NOT NULL DEFAULT ''"),
    ("qb_items", "item_license", "TEXT NOT NULL DEFAULT ''"),
    ("qb_items", "item_attribution", "TEXT NOT NULL DEFAULT ''"),
    # Which process holds a running exercise-index build (a claim, so two workers never build one source).
    ("qb_exercise_index", "build_owner", "TEXT NOT NULL DEFAULT ''"),
)

#: Columns removed after earlier releases, as ``(table, column)``. ``ensure_schema`` drops them in place, the one
#: exception to the add-only rule. No bundled index, view, trigger, or constraint references a dropped column. An
#: index an older database built on that table over one is dropped with it; a view, trigger or table constraint
#: that names one is not ours to rewrite, so the column then stays (unread and unwritten) and the migration still
#: completes.
#:
#: The drop is one-way and deliberate: the stored flags are lost, and nothing in this
#: build enforces them any more. A source an older release marked ``ai_restricted``, non-commercial or
#: non-share-alike is posed like any other enabled source, and a CC BY-NC source is switched on like any other:
#: the licence is plain metadata. Back up ``qb.sqlite3`` before the first upgraded start. Rolling the code back to
#: a release that still selects or writes these columns needs them restored first (``ALTER TABLE qb_sources ADD
#: COLUMN "<name>" INTEGER NOT NULL DEFAULT 0``); the old values cannot be recovered, so the flags must be
#: re-entered by hand. For the same reason every worker must run the migrated build: a process of an older build
#: fails its own column reads against the migrated bank until the columns are restored.
DROPPED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("qb_sources", "ai_restricted"),
    ("qb_sources", "redistributable"),
    ("qb_sources", "non_commercial"),
    ("qb_sources", "share_alike"),
)

#: Indexes that cover columns in ``ADDED_COLUMNS``. They are created after those columns exist, so a fresh database
#: and an old one take the same path.
ADDED_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_qb_items_local ON qb_items(source_id, local_id)",
    "CREATE INDEX IF NOT EXISTS idx_qb_items_topic ON qb_items(source_id, topic_key)",
)


class _SchemaSql:
    """Whole-name checks over the SQL text SQLite keeps in ``sqlite_master``.

    The helper sits on a class rather than the module (this package defines no module-level
    function). ``ensure_schema`` uses it to tell a real reference to a table or column from a longer identifier
    that merely contains the same word.
    """

    @staticmethod
    def mentions_identifier(sql: str, identifier: str) -> bool:
        """Whether ``sql`` mentions ``identifier`` as a whole name, not as part of a longer one."""
        pattern = rf"(?<![A-Za-z0-9_]){re.escape(identifier)}(?![A-Za-z0-9_])"
        return re.search(pattern, sql, re.IGNORECASE) is not None


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create every ``qb_*`` object if missing, add the columns in ``ADDED_COLUMNS`` an older database lacks, drop
    the columns in ``DROPPED_COLUMNS`` it still has, and record the migration marker once. Safe to run repeatedly.

    A legacy column is only dropped when that cannot break the bank: SQLite must support ``DROP COLUMN``, and no
    view, trigger or table constraint may still name the column. An index over the column goes only with the
    column: if the drop is refused, the index is restored. Any other blocker leaves the column at its last value
    and warns instead of failing the whole migration, because readers and writers of this build ignore the column
    either way."""
    conn.executescript(_DDL)
    for table, column, definition in ADDED_COLUMNS:
        present = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if column in present:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except sqlite3.OperationalError as exc:
            # Another process added it between the check and the ALTER: the column is there, which is the goal.
            if "duplicate column name" not in str(exc).lower():
                raise
    for table, column in DROPPED_COLUMNS:
        present = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in present:
            continue
        if sqlite3.sqlite_version_info < (3, 35, 0):
            warnings.warn(
                f"leaving the unused column {table}.{column} in place: SQLite {sqlite3.sqlite_version} predates"
                " DROP COLUMN (3.35)",
                RuntimeWarning,
                stacklevel=2,
            )
            continue
        # Only objects attached to this table can depend on its column: an index or trigger on another table whose
        # SQL happens to contain the same word (a column of that table, say) is unrelated. Whole-name matching
        # ignores a longer identifier such as ``share_alike_notes``. ``sql IS NOT NULL`` skips the implicit
        # indexes SQLite creates for PRIMARY KEY / UNIQUE, which cannot be dropped by name.
        dependents = [
            (str(row[0]), str(row[1]))
            for row in conn.execute(
                "SELECT type, name, sql FROM sqlite_master "
                "WHERE type IN ('index', 'trigger') AND tbl_name = ? AND sql IS NOT NULL",
                (table,),
            )
            if _SchemaSql.mentions_identifier(str(row[2]), column)
        ]
        # A view's ``tbl_name`` is its own name, so it cannot be found through the table filter above. A view is a
        # dependent only when its SQL reads both this table and this column.
        view_blockers = [
            f"view {name}"
            for name, sql in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'view' AND sql IS NOT NULL"
            )
            if _SchemaSql.mentions_identifier(str(sql), table)
            and _SchemaSql.mentions_identifier(str(sql), column)
        ]
        # Decide first: a view or trigger keeps the column, so its indexes must stay too.
        blockers = view_blockers + [
            f"{kind} {name}" for kind, name in dependents if kind != "index"
        ]
        if blockers:
            warnings.warn(
                f"leaving the unused column {table}.{column} in place: schema objects reference it: {', '.join(blockers)}",
                RuntimeWarning,
                stacklevel=2,
            )
            continue
        # A process from an older build reads the dropped columns and fails against the migrated bank, so every
        # process of the app must be restarted together on upgrade (a single-host compose restart does this).
        # Drop the indexes and the column in one savepoint: if the drop is still refused (a table-level CHECK
        # constraint, say), rolling back restores the indexes so the untouched column keeps them.
        savepoint = "qbank_drop_legacy_column"
        conn.execute(f"SAVEPOINT {savepoint}")
        try:
            for kind, name in dependents:
                if kind == "index":
                    # An index over a column that is going away only blocks the drop; remove it with its column.
                    conn.execute(f'DROP INDEX IF EXISTS "{name}"')
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        except sqlite3.OperationalError as exc:
            # A CHECK or other table constraint may name the column; keep the column (and its indexes) instead of
            # rebuilding the table.
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
            warnings.warn(
                f"leaving the unused column {table}.{column} in place: {exc}",
                RuntimeWarning,
                stacklevel=2,
            )
        else:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
    for statement in ADDED_INDEXES:
        conn.execute(statement)
    conn.execute("INSERT OR IGNORE INTO qb_meta (key, value) VALUES ('schema_version', ?)", (MIGRATION_MARKER,))
    conn.commit()
