# Modified by the Gradus project, 2026.
"""Academic database paths, connection lifetime, schema, and migration lifecycle."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import threading
import time
from typing import Any, ClassVar, Literal
from urllib.parse import quote
import uuid

from pydantic import ValidationError

from deeptutor.learning.course_repository import CourseRepository
from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.path_repository import PathRepository
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.services.file_io import atomic_write_text

logger = logging.getLogger(__name__)
_schema_lock = threading.RLock()
_initialized_db_paths: set[Path] = set()


class LearningBackupIntegrityError(sqlite3.DatabaseError):
    """A completed academic backup failed SQLite's integrity check."""


class LearningDatabase:
    """Own physical persistence; Stores retain their compatibility and orchestration seams."""

    _DB_FILENAME = "mastery.sqlite3"
    DEFAULT_BUSY_TIMEOUT_MS = 30000
    _initialize_on_connect = True

    def __init__(self, root: Path | None = None, *, initialize: bool = True) -> None:
        """Open the store at ``root`` (or the app-owned default).

        ``initialize=False`` skips the V1→V2 workspace migration, directory creation,
        and schema migration. That is for callers that only read a
        database they know already exists (a per-turn lookup inside a time budget);
        creating or upgrading a store stays with the default path.
        """
        if root is None:
            from deeptutor.learning import storage

            learning_root = storage.get_path_service().get_workspace_dir() / "learning"
            if initialize:
                # Explicit roots are used by tests and SDK callers as direct store
                # directories.  The app-owned default is the only location that
                # participates in the one-way workspace V1 → V2 migration.

                from deeptutor.learning.migration import prepare_mastery_v2_root

                self._root = prepare_mastery_v2_root(learning_root)
            else:
                from deeptutor.learning.migration import mastery_v2_root

                self._root = mastery_v2_root(learning_root)
        else:
            self._root = Path(root)
        if initialize:
            self._root.mkdir(parents=True, exist_ok=True)
        #: ``initialize=False`` means "probe an existing database": every later
        #: ``_connect`` must keep skipping the schema migration, not only the
        #: constructor.
        self._initialize_on_connect = bool(initialize)
        if initialize:
            self.ensure_initialized()

    @property
    def db_path(self) -> Path:
        return Path(self._root) / self._DB_FILENAME

    @property
    def _initialized(self) -> bool:
        return self.db_path.resolve() in _initialized_db_paths

    @_initialized.setter
    def _initialized(self, value: bool) -> None:
        key = self.db_path.resolve()
        if value:
            _initialized_db_paths.add(key)
        else:
            _initialized_db_paths.discard(key)

    @property
    def event_scope(self) -> str:
        """Stable workspace identity used by the process-local wake-up hub."""

        return str(Path(self._root).resolve())

    def ensure_initialized(self) -> None:
        db_path = self.db_path.resolve()
        if self.db_path.exists() and self._initialized:
            return
        with _schema_lock:
            if self.db_path.exists() and db_path in _initialized_db_paths:
                self._initialized = True
                return
            Path(self._root).mkdir(parents=True, exist_ok=True)
            with self.connect(initialize=False) as conn:
                LearningDataSchema.require_document_ids(conn)
                conn.executescript(
                    """
                    PRAGMA journal_mode = WAL;

                    CREATE TABLE IF NOT EXISTS condition_similarity_jobs (
                        user_id TEXT NOT NULL,
                        target TEXT NOT NULL,
                        reference TEXT NOT NULL,
                        finished_at_ns INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY(user_id,target,reference)
                    );

                    CREATE TABLE IF NOT EXISTS condition_pairs (
                        user_id TEXT NOT NULL CHECK(length(trim(user_id))>0),
                        target_course_id TEXT NOT NULL,
                        target_path_id TEXT NOT NULL,
                        target_kp_id TEXT NOT NULL,
                        target_version TEXT NOT NULL,
                        target_condition_id TEXT NOT NULL,
                        reference_course_id TEXT NOT NULL,
                        reference_path_id TEXT NOT NULL,
                        reference_kp_id TEXT NOT NULL,
                        reference_version TEXT NOT NULL,
                        reference_condition_id TEXT NOT NULL,
                        is_similar INTEGER NOT NULL CHECK(is_similar IN (0,1)),
                        decided_at REAL NOT NULL
                            CHECK(abs(decided_at)<=1.7976931348623157e308),
                        CHECK(target_course_id!=reference_course_id),
                        PRIMARY KEY(user_id,target_course_id,target_path_id,target_kp_id,
                            target_version,target_condition_id,reference_course_id,
                            reference_path_id,reference_kp_id,reference_version,
                            reference_condition_id)
                    );

                    CREATE TABLE IF NOT EXISTS turn_record_refs (
                        user_id TEXT NOT NULL CHECK(length(trim(user_id))>0),
                        session_id TEXT NOT NULL CHECK(length(trim(session_id))>0),
                        turn_id TEXT NOT NULL CHECK(length(trim(turn_id))>0),
                        ref TEXT NOT NULL CHECK(length(ref) BETWEEN 2 AND 4
                            AND substr(ref,2) NOT GLOB '*[^0-9]*'),
                        kind TEXT NOT NULL CHECK(kind IN ('mastery','trait','conversation')),
                        path_id TEXT CHECK(length(trim(path_id))>0),
                        kp_id TEXT CHECK(length(trim(kp_id))>0),
                        conditions_version TEXT CHECK(length(trim(conditions_version))>0),
                        condition_id TEXT CHECK(length(trim(condition_id))>0),
                        trait_id TEXT CHECK(length(trim(trait_id))>0),
                        source_session_id TEXT CHECK(length(trim(source_session_id))>0),
                        expires_at REAL NOT NULL
                            CHECK(abs(expires_at)<=1.7976931348623157e308),
                        PRIMARY KEY(user_id,session_id,turn_id,ref),
                        CHECK((kind='mastery' AND substr(ref,1,1)='m')
                            OR (kind='trait' AND substr(ref,1,1)='t')
                            OR (kind='conversation' AND substr(ref,1,1)='c')),
                        CHECK(
                            (kind='mastery' AND path_id IS NOT NULL AND kp_id IS NOT NULL
                                AND conditions_version IS NOT NULL AND trait_id IS NULL
                                AND source_session_id IS NULL)
                            OR (kind='trait' AND trait_id IS NOT NULL AND path_id IS NULL
                                AND kp_id IS NULL AND conditions_version IS NULL
                                AND condition_id IS NULL AND source_session_id IS NULL)
                            OR (kind='conversation' AND source_session_id IS NOT NULL
                                AND path_id IS NULL AND kp_id IS NULL
                                AND conditions_version IS NULL AND condition_id IS NULL
                                AND trait_id IS NULL)
                        )
                    );
                    CREATE INDEX IF NOT EXISTS idx_turn_record_refs_expiry
                        ON turn_record_refs(expires_at);

                    CREATE TABLE IF NOT EXISTS mastery_paths (
                        path_id TEXT PRIMARY KEY,
                        state_json TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        owner_session_id TEXT NOT NULL DEFAULT ''
                    );

                    -- Membership, not history: at most one row per session.
                    -- The unique index below is what makes a conversation
                    -- claimed by two paths structurally impossible.
                    CREATE TABLE IF NOT EXISTS mastery_path_sessions (
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        session_id TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        last_seen_at REAL NOT NULL,
                        PRIMARY KEY(path_id, session_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_mastery_sessions_session
                        ON mastery_path_sessions(session_id, last_seen_at DESC);

                    CREATE TABLE IF NOT EXISTS mastery_interactions (
                        interaction_id TEXT PRIMARY KEY,
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        status TEXT NOT NULL,
                        question_json TEXT NOT NULL,
                        session_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        user_answer TEXT NOT NULL DEFAULT '',
                        result_json TEXT NOT NULL DEFAULT '{}',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_mastery_interactions_path
                        ON mastery_interactions(path_id, created_at DESC);
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_mastery_one_active_interaction
                        ON mastery_interactions(path_id)
                        WHERE status IN ('registered', 'awaiting_input', 'answered');

                    CREATE TABLE IF NOT EXISTS mastery_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        revision INTEGER NOT NULL,
                        event_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL DEFAULT '{}',
                        session_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_mastery_events_path_revision
                        ON mastery_events(path_id, revision, id);

                    CREATE TABLE IF NOT EXISTS mastery_learning_evidence (
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        ordinal INTEGER NOT NULL,
                        knowledge_point_id TEXT NOT NULL,
                        timestamp REAL NOT NULL,
                        source TEXT NOT NULL,
                        assessment_type TEXT NOT NULL,
                        result TEXT NOT NULL,
                        quality REAL,
                        session_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        evidence_json TEXT NOT NULL,
                        PRIMARY KEY(path_id, ordinal)
                    );
                    CREATE INDEX IF NOT EXISTS idx_mastery_evidence_kp_time
                        ON mastery_learning_evidence(path_id, knowledge_point_id, timestamp DESC);

                    CREATE TABLE IF NOT EXISTS mastery_schema_migrations (
                        name TEXT PRIMARY KEY,
                        applied_at REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS mastery_path_leases (
                        path_id TEXT PRIMARY KEY REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        session_id TEXT NOT NULL,
                        turn_id TEXT NOT NULL UNIQUE,
                        acquired_at REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS mastery_topic_meta (
                        path_id TEXT PRIMARY KEY REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        goal TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        emoji TEXT NOT NULL DEFAULT '🧭',
                        map_seed INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS mastery_topic_sources (
                        source_id TEXT PRIMARY KEY,
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        kind TEXT NOT NULL,
                        external_id TEXT NOT NULL DEFAULT '',
                        label TEXT NOT NULL,
                        excerpt TEXT NOT NULL DEFAULT '',
                        position INTEGER NOT NULL DEFAULT 0,
                        available INTEGER NOT NULL DEFAULT 1,
                        metadata_json TEXT NOT NULL DEFAULT '{}',
                        created_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_mastery_topic_sources_path
                        ON mastery_topic_sources(path_id, position);

                    -- Learner-created review interval strategies. Preset
                    -- templates live in code and are never stored here; a
                    -- path's binding snapshots whatever it needs, so deleting
                    -- a row never corrupts existing scheduling.
                    CREATE TABLE IF NOT EXISTS mastery_review_strategies (
                        template_id TEXT PRIMARY KEY,
                        strategy_json TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_mastery_review_strategies_created
                        ON mastery_review_strategies(created_at DESC);
                    """
                )
                self._converge_single_membership(conn)
                CourseSchema.ensure(conn)
                # Teaching-data tables, the effective-event view and the turn-record counters.
                LearningDataSchema.ensure(conn)
                self._point_learning_schema(conn)
                # V2 metadata is a persisted part of every topic, not a
                # runtime-only fallback. Existing V1 paths receive neutral,
                # deterministic metadata during schema initialization; their
                # learning state and session bindings remain untouched.
                legacy_topics = conn.execute(
                    """
                    SELECT path_id, created_at, updated_at
                    FROM mastery_paths
                    WHERE path_id NOT IN (SELECT path_id FROM mastery_topic_meta)
                    """
                ).fetchall()
                for row in legacy_topics:
                    path_id = str(row["path_id"])
                    conn.execute(
                        """
                        INSERT INTO mastery_topic_meta (
                            path_id, goal, description, emoji, map_seed, status,
                            created_at, updated_at
                        ) VALUES (?, '', '', '🧭', ?, 'active', ?, ?)
                        """,
                        (
                            path_id,
                            PathRepository._default_map_seed(path_id),
                            float(row["created_at"]),
                            float(row["updated_at"]),
                        ),
                    )
                migration = "learning_evidence_projection_v1"
                already_applied = conn.execute(
                    "SELECT 1 FROM mastery_schema_migrations WHERE name = ?",
                    (migration,),
                ).fetchone()
                if already_applied is None:
                    for row in conn.execute(
                        "SELECT path_id, state_json, revision FROM mastery_paths"
                    ).fetchall():
                        try:
                            progress = PathRepository._progress_from_row(row)
                        except (TypeError, ValueError, ValidationError, json.JSONDecodeError):
                            logger.warning(
                                "Skipping evidence projection for invalid path %s", row["path_id"]
                            )
                            continue
                        PathRepository(conn).sync_evidence_projection(str(row["path_id"]), progress)
                    conn.execute(
                        "INSERT INTO mastery_schema_migrations(name, applied_at) VALUES (?, ?)",
                        (migration, time.time()),
                    )
                conn.commit()
            self._initialized = True

    @staticmethod
    def _point_learning_schema(conn: sqlite3.Connection) -> None:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS student_off_course_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL, session_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done','skipped')),
                kp_id TEXT, source_course_id TEXT, source_path_id TEXT,
                created_at REAL NOT NULL,
                UNIQUE(user_id,session_id,turn_id)
            );
            CREATE INDEX IF NOT EXISTS idx_student_off_course_pending
                ON student_off_course_turns(user_id,path_id,status,created_at,id);
            CREATE TABLE IF NOT EXISTS off_course_learning_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_key TEXT NOT NULL,
                user_id TEXT NOT NULL,
                path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                kp_id TEXT NOT NULL CHECK(length(kp_id)>0),
                entry_type TEXT NOT NULL CHECK(entry_type IN ('teaching_turn','answer')),
                session_id TEXT NOT NULL CHECK(length(session_id)>0),
                turn_id TEXT NOT NULL CHECK(length(turn_id)>0), message_id TEXT,
                source_event_id TEXT, source_ref TEXT NOT NULL,
                relation TEXT, coverage TEXT, learner_said TEXT, taught TEXT, answer_ref TEXT,
                origin TEXT NOT NULL CHECK(origin IN ('tm_v3','native','grading','migration')),
                occurred_at REAL NOT NULL CHECK(abs(occurred_at)<=1.7976931348623157e308),
                delivered_at REAL CHECK(abs(delivered_at)<=1.7976931348623157e308),
                delivery_ref_json TEXT,
                created_at REAL NOT NULL CHECK(abs(created_at)<=1.7976931348623157e308),
                reported_at REAL CHECK(abs(reported_at)<=1.7976931348623157e308),
                CHECK(origin!='tm_v3' OR source_event_id IS NOT NULL),
                CHECK((entry_type='teaching_turn' AND relation IS NOT NULL
                    AND relation IN ('teach','qa') AND coverage IS NOT NULL
                    AND coverage IN ('partial','complete')
                    AND learner_said IS NOT NULL AND length(learner_said) BETWEEN 1 AND 120
                    AND taught IS NOT NULL AND length(taught) BETWEEN 1 AND 200
                    AND instr(learner_said,char(10))=0 AND instr(learner_said,char(13))=0
                    AND instr(taught,char(10))=0 AND instr(taught,char(13))=0
                    AND answer_ref IS NULL)
                  OR (entry_type='answer' AND answer_ref IS NOT NULL AND length(answer_ref)>0
                    AND relation IS NULL AND coverage IS NULL
                    AND learner_said IS NULL AND taught IS NULL)),
                UNIQUE(user_id,entry_key)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS uq_off_course_teaching_turn
                ON off_course_learning_records(user_id,session_id,turn_id,kp_id)
                WHERE entry_type='teaching_turn';
            CREATE UNIQUE INDEX IF NOT EXISTS uq_off_course_answer
                ON off_course_learning_records(user_id,source_ref,kp_id)
                WHERE entry_type='answer';
            CREATE INDEX IF NOT EXISTS idx_off_course_time
                ON off_course_learning_records(user_id,path_id,kp_id,occurred_at,id);
            CREATE INDEX IF NOT EXISTS idx_off_course_state
                ON off_course_learning_records(user_id,path_id,kp_id,entry_type,relation,coverage);
            CREATE INDEX IF NOT EXISTS idx_off_course_turn
                ON off_course_learning_records(user_id,session_id,turn_id);
            CREATE INDEX IF NOT EXISTS idx_off_course_message
                ON off_course_learning_records(user_id,session_id,message_id)
                WHERE message_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_off_course_session
                ON off_course_learning_records(user_id,session_id,id);
            CREATE TABLE IF NOT EXISTS point_learning_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_key TEXT NOT NULL,
                user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                course_id TEXT NOT NULL CHECK(length(course_id)>0),
                path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                kp_id TEXT NOT NULL CHECK(length(kp_id)>0),
                entry_type TEXT NOT NULL CHECK(entry_type IN ('teaching_turn','answer')),
                session_id TEXT NOT NULL CHECK(length(session_id)>0),
                turn_id TEXT NOT NULL CHECK(length(turn_id)>0), message_id TEXT,
                source_event_id TEXT, source_ref TEXT NOT NULL,
                relation TEXT, coverage TEXT, learner_said TEXT, taught TEXT, answer_ref TEXT,
                origin TEXT NOT NULL CHECK(origin IN ('tm_v3','native','grading','migration')),
                occurred_at REAL NOT NULL CHECK(abs(occurred_at)<=1.7976931348623157e308),
                delivered_at REAL CHECK(abs(delivered_at)<=1.7976931348623157e308),
                delivery_ref_json TEXT,
                created_at REAL NOT NULL CHECK(abs(created_at)<=1.7976931348623157e308),
                reported_at REAL CHECK(abs(reported_at)<=1.7976931348623157e308),
                CHECK(origin!='tm_v3' OR source_event_id IS NOT NULL),
                CHECK((entry_type='teaching_turn' AND relation IS NOT NULL
                    AND relation IN ('teach','qa') AND coverage IS NOT NULL
                    AND coverage IN ('partial','complete')
                    AND learner_said IS NOT NULL AND length(learner_said) BETWEEN 1 AND 120
                    AND taught IS NOT NULL AND length(taught) BETWEEN 1 AND 200
                    AND instr(learner_said,char(10))=0 AND instr(learner_said,char(13))=0
                    AND instr(taught,char(10))=0 AND instr(taught,char(13))=0
                    AND answer_ref IS NULL)
                  OR (entry_type='answer' AND answer_ref IS NOT NULL AND length(answer_ref)>0
                    AND relation IS NULL AND coverage IS NULL
                    AND learner_said IS NULL AND taught IS NULL)),
                UNIQUE(user_id,workspace_id,entry_key)
            );
            CREATE UNIQUE INDEX IF NOT EXISTS uq_point_teaching_turn
                ON point_learning_records(user_id,workspace_id,session_id,turn_id,kp_id)
                WHERE entry_type='teaching_turn';
            CREATE UNIQUE INDEX IF NOT EXISTS uq_point_answer
                ON point_learning_records(user_id,workspace_id,source_ref,kp_id)
                WHERE entry_type='answer';
            CREATE INDEX IF NOT EXISTS idx_point_time
                ON point_learning_records(user_id,workspace_id,path_id,kp_id,occurred_at,id);
            CREATE INDEX IF NOT EXISTS idx_point_state
                ON point_learning_records(user_id,workspace_id,path_id,kp_id,
                    entry_type,relation,coverage);
            CREATE INDEX IF NOT EXISTS idx_point_turn
                ON point_learning_records(user_id,workspace_id,session_id,turn_id);
            CREATE INDEX IF NOT EXISTS idx_point_message
                ON point_learning_records(user_id,workspace_id,session_id,message_id)
                WHERE message_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_point_session
                ON point_learning_records(user_id,workspace_id,session_id,id);
            CREATE VIEW IF NOT EXISTS learning_record_index AS
                SELECT * FROM point_learning_records
                UNION ALL
                SELECT id,entry_key,user_id,'' AS workspace_id,NULL AS course_id,path_id,kp_id,
                    entry_type,session_id,turn_id,message_id,source_event_id,source_ref,
                    relation,coverage,learner_said,taught,answer_ref,origin,occurred_at,
                    delivered_at,delivery_ref_json,created_at,reported_at
                FROM off_course_learning_records;
            CREATE TABLE IF NOT EXISTS mastery_judgement_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                session_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                turn_at REAL NOT NULL, points_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK(status IN ('pending','judged','skipped')),
                failures INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
                UNIQUE(user_id,workspace_id,path_id,session_id,turn_id)
            );
            CREATE INDEX IF NOT EXISTS idx_mastery_judgement_pending
                ON mastery_judgement_queue(user_id,workspace_id,path_id,status,turn_at,id);
            CREATE TABLE IF NOT EXISTS mastery_judgement_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                queue_id INTEGER NOT NULL REFERENCES mastery_judgement_queue(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                session_id TEXT NOT NULL, turn_id TEXT NOT NULL,
                success INTEGER NOT NULL CHECK(success IN (0,1)),
                error TEXT NOT NULL, elapsed_seconds REAL NOT NULL,
                starting_characters INTEGER NOT NULL, tool_rounds INTEGER NOT NULL,
                revised_earlier_turn INTEGER NOT NULL,
                estimated_tokens INTEGER NOT NULL, usage_source TEXT NOT NULL, cost_usd REAL,
                accepted_entries INTEGER NOT NULL, rejected_entries INTEGER NOT NULL,
                prediction_misses INTEGER NOT NULL, calibration_json TEXT NOT NULL,
                outcome_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS condition_evidence_exclusions (
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                knowledge_point_id TEXT NOT NULL,
                conditions_version TEXT NOT NULL,
                condition_number TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                evidence_key TEXT NOT NULL,
                PRIMARY KEY(user_id,workspace_id,knowledge_point_id,conditions_version,
                            condition_number,session_id,turn_id,evidence_key)
            );
            CREATE TABLE IF NOT EXISTS learning_trait_evidence_exclusions (
                user_id TEXT NOT NULL,
                trait_id TEXT NOT NULL,
                trait_key TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                role TEXT NOT NULL,
                evidence_key TEXT NOT NULL,
                evidence_id INTEGER NOT NULL,
                PRIMARY KEY(user_id,trait_id,session_id,turn_id,role,evidence_key,evidence_id)
            );
            CREATE INDEX IF NOT EXISTS idx_trait_evidence_exclusions_key
                ON learning_trait_evidence_exclusions(user_id,trait_key,session_id,turn_id,role);
            CREATE INDEX IF NOT EXISTS idx_trait_evidence_exclusions_dependency
                ON learning_trait_evidence_exclusions(user_id,evidence_id);
            CREATE TABLE IF NOT EXISTS condition_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                knowledge_point_id TEXT NOT NULL,
                conditions_version TEXT NOT NULL,
                condition_number TEXT NOT NULL,
                condition_text TEXT NOT NULL,
                result TEXT NOT NULL CHECK(result IN ('met','not_met')),
                independent TEXT CHECK(independent IN ('independent','prompted')),
                learner_quote TEXT NOT NULL,
                evidence_description TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                turn_date TEXT NOT NULL,
                turn_at REAL NOT NULL,
                assessed_at REAL NOT NULL,
                next_check TEXT NOT NULL,
                misconception TEXT
            );
            CREATE TABLE IF NOT EXISTS learning_trait_pending_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                turn_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done')),
                failures INTEGER NOT NULL DEFAULT 0,
                UNIQUE(user_id,session_id,turn_id)
            );
            CREATE INDEX IF NOT EXISTS idx_learning_trait_pending_turns_scope
                ON learning_trait_pending_turns(user_id,status,turn_at);
            CREATE TABLE IF NOT EXISTS learning_traits (
                id TEXT PRIMARY KEY NOT NULL,
                user_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN (
                    'anchor_contrast','worked_cases','entry_concreteness','why_kind',
                    'explicitness','knowledge_structure','help_after_attempt','justification')),
                statement TEXT NOT NULL CHECK(length(trim(statement))>0),
                situation TEXT NOT NULL CHECK(length(trim(situation))>0),
                failure_boundary TEXT NOT NULL CHECK(length(trim(failure_boundary))>0),
                approach TEXT NOT NULL CHECK(length(trim(approach))>0),
                tutor_use TEXT NOT NULL CHECK(length(trim(tutor_use))>0),
                alternatives_json TEXT NOT NULL
                    CHECK(json_valid(alternatives_json) AND json_type(alternatives_json)='array'),
                next_check TEXT NOT NULL CHECK(length(trim(next_check))>0),
                counterexample_searched INTEGER NOT NULL CHECK(counterexample_searched IN (0,1)),
                confidence TEXT NOT NULL CHECK(confidence IN ('weak','confirmed')),
                created_at REAL NOT NULL, updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_learning_traits_scope
                ON learning_traits(user_id);
            CREATE TABLE IF NOT EXISTS learning_trait_evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trait_id TEXT NOT NULL REFERENCES learning_traits(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN (
                    'support_stuck','support_worked','counterexample')),
                source TEXT NOT NULL CHECK(source IN ('conversation','prefill')),
                session_id TEXT NOT NULL CHECK(length(trim(session_id))>0),
                hint_level TEXT NOT NULL CHECK(hint_level IN (
                    'none','partial','route_given','full_derivation','missing')),
                paths_offered INTEGER NOT NULL CHECK(paths_offered>=0),
                same_problem INTEGER NOT NULL CHECK(same_problem IN (0,1)),
                occurred_at REAL NOT NULL,
                learner_quote TEXT CHECK(length(learner_quote)<=200
                    AND instr(learner_quote,char(10))=0 AND instr(learner_quote,char(13))=0),
                quote_turn_id TEXT,
                note TEXT NOT NULL CHECK(length(trim(note))>0),
                excluded INTEGER NOT NULL DEFAULT 0 CHECK(excluded IN (0,1)),
                CHECK(learner_quote IS NULL OR
                    (quote_turn_id IS NOT NULL AND length(trim(quote_turn_id))>0))
            );
            CREATE INDEX IF NOT EXISTS idx_learning_trait_evidence_session
                ON learning_trait_evidence(user_id,session_id);
            CREATE TABLE IF NOT EXISTS learning_trait_evidence_turns (
                evidence_id INTEGER NOT NULL
                    REFERENCES learning_trait_evidence(id) ON DELETE CASCADE,
                turn_id TEXT NOT NULL CHECK(length(trim(turn_id))>0),
                PRIMARY KEY(evidence_id,turn_id)
            );
            CREATE TABLE IF NOT EXISTS learning_trait_removals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                trait_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN (
                    'anchor_contrast','worked_cases','entry_concreteness','why_kind',
                    'explicitness','knowledge_structure','help_after_attempt','justification')),
                statement TEXT NOT NULL CHECK(length(trim(statement))>0),
                situation TEXT NOT NULL CHECK(length(trim(situation))>0),
                reason TEXT NOT NULL CHECK(reason IN (
                    'counterexamples','alternative_confirmed','student_deleted')),
                removed_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_learning_trait_removals_scope
                ON learning_trait_removals(user_id,kind);
            CREATE TABLE IF NOT EXISTS learning_trait_removal_sessions (
                removal_id INTEGER NOT NULL
                    REFERENCES learning_trait_removals(id) ON DELETE CASCADE,
                session_id TEXT NOT NULL CHECK(length(trim(session_id))>0),
                role TEXT NOT NULL CHECK(role IN ('support','counterexample')),
                PRIMARY KEY(removal_id,session_id,role)
            );
            CREATE INDEX IF NOT EXISTS idx_condition_records_point
                ON condition_records(user_id,workspace_id,knowledge_point_id,
                    conditions_version,turn_at,id);
            CREATE INDEX IF NOT EXISTS idx_condition_records_session
                ON condition_records(user_id,workspace_id,session_id,turn_id);
            CREATE TABLE IF NOT EXISTS student_condition_self_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                knowledge_point_id TEXT NOT NULL,
                condition_number TEXT,
                learner_quote TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                reported_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_condition_self_reports_point
                ON student_condition_self_reports(user_id,workspace_id,knowledge_point_id,
                    reported_at,id);
            CREATE TABLE IF NOT EXISTS condition_misconceptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                knowledge_point_id TEXT NOT NULL,
                conditions_version TEXT NOT NULL,
                text TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                corrected_at REAL,
                corrected_session_id TEXT,
                corrected_turn_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_condition_misconceptions_open
                ON condition_misconceptions(user_id,workspace_id,knowledge_point_id,
                    conditions_version,corrected_at);
            CREATE INDEX IF NOT EXISTS idx_condition_self_reports_session
                ON student_condition_self_reports(user_id,workspace_id,session_id,turn_id);
            CREATE TABLE IF NOT EXISTS condition_mastery_states (
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                knowledge_point_id TEXT NOT NULL,
                conditions_version TEXT NOT NULL,
                mastery TEXT NOT NULL CHECK(mastery IN (
                    'unassessed','not_mastered','partially_mastered','mastered'
                )),
                synthesis_json TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY(user_id,workspace_id,knowledge_point_id,conditions_version)
            );
            CREATE INDEX IF NOT EXISTS idx_condition_mastery_point
                ON condition_mastery_states(user_id,workspace_id,knowledge_point_id);
            CREATE TABLE IF NOT EXISTS mastery_off_course_paths (
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                path_id TEXT NOT NULL UNIQUE REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                PRIMARY KEY(user_id,workspace_id)
            );
            CREATE TABLE IF NOT EXISTS mastery_off_course_queue (
                user_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id TEXT NOT NULL,
                course_id TEXT NOT NULL CHECK(length(course_id)>0),
                source_path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                created_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','done','skipped')),
                kp_id TEXT,
                PRIMARY KEY(user_id,workspace_id,session_id,turn_id)
            );
            CREATE TABLE IF NOT EXISTS point_learning_navigation_facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                course_id TEXT NOT NULL CHECK(length(course_id)>0),
                path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                kp_id TEXT NOT NULL CHECK(length(kp_id)>0),
                session_id TEXT NOT NULL CHECK(length(session_id)>0),
                turn_id TEXT NOT NULL CHECK(length(turn_id)>0),
                navigation TEXT NOT NULL CHECK(navigation IN ('next','jump')),
                note TEXT NOT NULL DEFAULT '',
                occurred_at REAL NOT NULL CHECK(abs(occurred_at)<=1.7976931348623157e308),
                created_at REAL NOT NULL CHECK(abs(created_at)<=1.7976931348623157e308),
                UNIQUE(user_id,workspace_id,session_id,turn_id)
            );
            CREATE INDEX IF NOT EXISTS idx_point_navigation_time
                ON point_learning_navigation_facts(user_id,workspace_id,path_id,occurred_at,id);
            CREATE TABLE IF NOT EXISTS point_learning_record_receipts (
                user_id TEXT NOT NULL, workspace_id TEXT NOT NULL, session_id TEXT NOT NULL,
                ref_kind TEXT NOT NULL CHECK(ref_kind IN ('turn','message')), ref_id TEXT NOT NULL,
                focus_hash TEXT, source_event_id TEXT, accepted_at REAL,
                revoked_at REAL, change_event_id TEXT,
                CHECK((focus_hash IS NULL AND accepted_at IS NULL)
                    OR (ref_kind='turn' AND focus_hash IS NOT NULL AND accepted_at IS NOT NULL)),
                PRIMARY KEY(user_id,workspace_id,session_id,ref_kind,ref_id)
            );
            CREATE INDEX IF NOT EXISTS idx_point_receipt_session
                ON point_learning_record_receipts(user_id,workspace_id,session_id);
        """)
        misconception_columns = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(condition_misconceptions)")
        }
        for name in ("corrected_session_id", "corrected_turn_id"):
            if name not in misconception_columns:
                conn.execute(f"ALTER TABLE condition_misconceptions ADD COLUMN {name} TEXT")
        # Schema availability is independent of each owner's content migration.
        conn.execute(
            "INSERT OR IGNORE INTO mastery_schema_migrations(name,applied_at) VALUES (?,?)",
            ("point_learning_records_v1", time.time()),
        )

    @staticmethod
    def _converge_single_membership(conn: sqlite3.Connection) -> None:
        """Bring an existing database onto the one-path-per-conversation rule.

        Two things used to live in ``mastery_path_sessions``: which path a
        conversation is *on*, and which conversation a scratch path belongs
        *to*. Because the second one has to survive, nothing ever deleted a
        row — so a conversation that moved to another path (``mastery_switch``,
        or simply being reopened from another topic's screen) stayed listed
        under the path it had left, and both topics went on claiming it.

        The two are separated here: ownership moves onto the path it is a
        property of, membership keeps only the most recent row per session,
        and a unique index makes the old shape unrepresentable from now on.
        Every step is idempotent, so this runs on each schema initialization.
        """

        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(mastery_paths)")}
        if "owner_session_id" not in columns:
            conn.execute(
                "ALTER TABLE mastery_paths ADD COLUMN owner_session_id TEXT NOT NULL DEFAULT ''"
            )
        binding_columns = {
            str(row["name"]) for row in conn.execute("PRAGMA table_info(mastery_path_sessions)")
        }
        if "owns_path" in binding_columns:
            # The owning session is the one that created the scratch path, so
            # the earliest claim wins if a database somehow carries several.
            conn.execute(
                """
                UPDATE mastery_paths SET owner_session_id = (
                    SELECT b.session_id FROM mastery_path_sessions b
                    WHERE b.path_id = mastery_paths.path_id AND b.owns_path = 1
                    ORDER BY b.created_at ASC LIMIT 1
                )
                WHERE owner_session_id = '' AND EXISTS (
                    SELECT 1 FROM mastery_path_sessions b
                    WHERE b.path_id = mastery_paths.path_id AND b.owns_path = 1
                )
                """
            )
        conn.execute(
            """
            DELETE FROM mastery_path_sessions
            WHERE rowid NOT IN (
                SELECT rowid FROM (
                    SELECT rowid, ROW_NUMBER() OVER (
                        PARTITION BY session_id ORDER BY last_seen_at DESC, rowid DESC
                    ) AS rank FROM mastery_path_sessions
                ) WHERE rank = 1
            )
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_mastery_sessions_membership
                ON mastery_path_sessions(session_id)
            """
        )

    @contextmanager
    def connect(
        self,
        *,
        initialize: bool = True,
        busy_timeout_ms: int | None = None,
        read_only: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        """Open one connection; ``busy_timeout_ms`` shortens the lock wait for read probes."""
        if initialize and self._initialize_on_connect and not read_only:
            self.ensure_initialized()
        wait_ms = (
            self.DEFAULT_BUSY_TIMEOUT_MS
            if busy_timeout_ms is None
            else max(0, int(busy_timeout_ms))
        )
        target = (
            f"file:{quote(self.db_path.resolve().as_posix(), safe='/')}?mode=ro"
            if read_only
            else self.db_path
        )
        conn = sqlite3.connect(
            target, timeout=wait_ms / 1000.0, isolation_level=None, uri=read_only
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA busy_timeout = {wait_ms}")
            yield conn
        finally:
            conn.close()

    @classmethod
    def default_db_path(cls) -> Path:
        """Where the app-owned store's database is, creating nothing.

        Constructing a store runs the V1 to V2 migration and writes the schema,
        which is the right thing for anyone about to read or teach a path and
        the wrong thing for a per-turn gate asking "does this learner have any
        mastery topics at all?". That gate probes this path first, so a learner
        who has never opened a topic never gets a store created for them.
        """
        from deeptutor.learning import storage
        from deeptutor.learning.migration import mastery_v2_root

        learning_root = storage.get_path_service().get_workspace_dir() / "learning"
        return mastery_v2_root(learning_root) / cls._DB_FILENAME

    @contextmanager
    def store_connection(
        self, store: Any, *, busy_timeout_ms: int | None = None
    ) -> Iterator[sqlite3.Connection]:
        """Retain the compatibility Store tracing seam at the physical boundary."""
        if busy_timeout_ms is None:
            with store._connect() as conn:
                yield conn
        else:
            with store._connect(busy_timeout_ms=busy_timeout_ms) as conn:
                yield conn

    @classmethod
    def for_path(cls, path: Path) -> LearningDatabase:
        """Open an explicit live, archive, or snapshot file without initialization."""
        database = cls(Path(path).parent, initialize=False)
        database._DB_FILENAME = Path(path).name
        return database

    @contextmanager
    def transaction(
        self,
        *,
        mode: Literal["DEFERRED", "IMMEDIATE"] | None = "IMMEDIATE",
        busy_timeout_ms: int | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> Iterator[sqlite3.Connection]:
        """A borrowed connection keeps Store tracing seams and never changes ownership."""
        if connection is None:
            with self.connect(busy_timeout_ms=busy_timeout_ms) as owned:
                with self.transaction(mode=mode, connection=owned) as conn:
                    yield conn
            return
        if mode is not None:
            if connection.in_transaction:
                raise sqlite3.OperationalError("connection is already in a transaction")
            connection.execute("BEGIN" if mode == "DEFERRED" else "BEGIN IMMEDIATE")
        try:
            yield connection
            if mode is not None:
                connection.commit()
        except BaseException:
            if mode is not None:
                connection.rollback()
            raise

    @staticmethod
    def ensure_rekey_refs(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TEMP TABLE IF NOT EXISTS _tm_rekey_refs (ref TEXT PRIMARY KEY)")

    @classmethod
    def prepare_mastery_v2_root(cls, learning_root: Path) -> Path:
        return _WorkspaceMigration.prepare_mastery_v2_root(learning_root)

    def checkpoint(self) -> None:
        _WorkspaceMigration._checkpoint_database(self.db_path)

    def is_empty_scaffold(self) -> bool:
        if not self.db_path.exists():
            return True
        with self.connect(initialize=False, read_only=True) as conn:
            tables = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            for row in tables:
                quoted = '"' + str(row[0]).replace('"', '""') + '"'
                if conn.execute(f"SELECT 1 FROM {quoted} LIMIT 1").fetchone():  # nosec B608
                    return False
        return True

    def backup_once(self, destination: Path) -> None:
        """Retain an intact snapshot on retry; create it before the first apply."""
        destination = Path(destination)
        if not destination.exists():
            self.backup_to(destination)
            return
        try:
            with self.for_path(destination).connect(initialize=False, read_only=True) as conn:
                self._validate_backup(conn)
        except LearningBackupIntegrityError:
            raise
        except sqlite3.DatabaseError as exc:
            raise LearningBackupIntegrityError("Existing academic backup is unreadable") from exc

    @staticmethod
    def _validate_backup(connection: sqlite3.Connection) -> None:
        if [row[0] for row in connection.execute("PRAGMA integrity_check")] != ["ok"]:
            raise LearningBackupIntegrityError("Academic database backup failed integrity check")
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if not {"mastery_paths", "tm_courses", "mastery_schema_migrations"} <= tables:
            raise LearningBackupIntegrityError(
                "Academic database backup is missing required tables"
            )

    def backup_to(self, destination: Path) -> None:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".partial")
        try:
            with self.connect(initialize=False, read_only=True) as original:
                copy = sqlite3.connect(partial)
                try:
                    original.backup(copy)
                    self._validate_backup(copy)
                finally:
                    copy.close()
            with partial.open("rb") as handle:
                os.fsync(handle.fileno())
            directory = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
                os.replace(partial, destination)
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            partial.unlink(missing_ok=True)

    def restore_from(self, snapshot: Path) -> None:
        snapshot = Path(snapshot)
        if not snapshot.exists():
            return
        with _schema_lock:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            original = sqlite3.connect(snapshot)
            try:
                with self.connect(initialize=False) as restored:
                    original.backup(restored)
            finally:
                original.close()
                self._initialized = False


class CourseSchema:
    """DDL, migration markers and the per-conversation cleanup of the course tables."""

    IDENTITY_MIGRATION = "tm_course_identity_v1"
    BOOKREF_PIN_MIGRATION = "tm_course_bookref_pin_v1"
    TABLES = (
        "tm_courses",
        "tm_course_aliases",
        "tm_session_courses",
        "tm_turn_records",
        "tm_course_proposals",
        "tm_deleted_sessions",
    )

    DDL = """
    CREATE TABLE IF NOT EXISTS academic_session_deletions (
      user_id TEXT NOT NULL,
      workspace_id TEXT NOT NULL,
      event_id TEXT NOT NULL,
      session_id TEXT NOT NULL,
      payload TEXT NOT NULL,
      PRIMARY KEY(user_id,workspace_id,event_id)
    );
    CREATE INDEX IF NOT EXISTS idx_academic_session_deletions_session
      ON academic_session_deletions(user_id,workspace_id,session_id);

    CREATE TABLE IF NOT EXISTS tm_courses (
      course_id TEXT PRIMARY KEY,
      user_id TEXT NOT NULL DEFAULT '',
      discipline TEXT NOT NULL,
      discipline_sub TEXT NOT NULL DEFAULT '',
      canonical_name TEXT NOT NULL,
      name_key TEXT NOT NULL,
      path_id TEXT NOT NULL UNIQUE REFERENCES mastery_paths(path_id),
      path_status TEXT NOT NULL DEFAULT 'draft' CHECK (path_status IN ('draft','designing','final')),
      kind TEXT NOT NULL DEFAULT 'multi_book' CHECK (kind IN ('multi_book','single_book')),
      books_json TEXT NOT NULL DEFAULT '[]',
      outline_prompted_at REAL,
      status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','archived')),
      origin TEXT NOT NULL DEFAULT 'user_create' CHECK (origin IN ('user_create','legacy_upgrade','migration')),
      revision INTEGER NOT NULL DEFAULT 1,
      created_at REAL NOT NULL,
      updated_at REAL NOT NULL,
      name TEXT GENERATED ALWAYS AS (canonical_name) VIRTUAL
    );
    CREATE INDEX IF NOT EXISTS idx_tm_courses_recent ON tm_courses(user_id, status, updated_at DESC);

    CREATE TABLE IF NOT EXISTS tm_course_aliases (
      course_id TEXT NOT NULL REFERENCES tm_courses(course_id) ON DELETE CASCADE,
      user_id TEXT NOT NULL DEFAULT '',
      discipline TEXT NOT NULL,
      alias TEXT NOT NULL,
      alias_key TEXT NOT NULL,
      source TEXT NOT NULL CHECK (source IN ('canonical','user','ai_suggested','migration')),
      created_at REAL NOT NULL,
      PRIMARY KEY (course_id, alias_key)
    );
    CREATE UNIQUE INDEX IF NOT EXISTS uq_tm_course_alias_key
      ON tm_course_aliases(user_id, discipline, alias_key);

    CREATE TABLE IF NOT EXISTS tm_session_courses (
      binding_id TEXT PRIMARY KEY,
      session_id TEXT NOT NULL,
      course_id TEXT NOT NULL DEFAULT '',
      state TEXT NOT NULL CHECK (state IN ('pending','bound','declined','ended')),
      source TEXT NOT NULL CHECK (source IN ('jev_auto','literal','user_pick','user_create',
                                             'path_entry','legacy_upgrade','user_switch','migration')),
      confirmed INTEGER NOT NULL DEFAULT 0,
      origin_turn_id TEXT NOT NULL DEFAULT '',
      created_at REAL NOT NULL,
      resolved_at REAL,
      ended_at REAL
    );
    CREATE UNIQUE INDEX IF NOT EXISTS uq_tm_session_open_binding
      ON tm_session_courses(session_id) WHERE ended_at IS NULL;
    CREATE INDEX IF NOT EXISTS idx_tm_session_courses_course ON tm_session_courses(course_id);

    CREATE TABLE IF NOT EXISTS tm_turn_records (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT NOT NULL,
      turn_id TEXT NOT NULL UNIQUE,
      message_id TEXT NOT NULL DEFAULT '',
      binding_id TEXT NOT NULL DEFAULT '',
      course_id TEXT NOT NULL DEFAULT '',
      path_id TEXT NOT NULL DEFAULT '',
      mode TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','superseded','cancelled','failed')),
      superseded_by_turn_id TEXT NOT NULL DEFAULT '',
      deterministic_json TEXT, gist TEXT, verbatim_json TEXT,
      created_at REAL NOT NULL,
      finished_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_tm_turn_records_session ON tm_turn_records(session_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_tm_turn_records_course ON tm_turn_records(course_id, created_at);
    CREATE INDEX IF NOT EXISTS idx_tm_turn_records_binding ON tm_turn_records(binding_id);
    CREATE INDEX IF NOT EXISTS idx_tm_turn_records_path ON tm_turn_records(path_id);

    CREATE TABLE IF NOT EXISTS tm_course_proposals (
      proposal_id TEXT PRIMARY KEY,
      session_id TEXT NOT NULL,
      turn_id TEXT NOT NULL,
      binding_id TEXT NOT NULL DEFAULT '',
      kind TEXT NOT NULL CHECK (kind IN ('attach_notice','candidates','create','shift','upgrade')),
      payload_json TEXT NOT NULL,
      jev_json TEXT NOT NULL DEFAULT '{}',
      status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','accepted','dismissed','superseded')),
      created_at REAL NOT NULL,
      resolved_at REAL
    );
    CREATE INDEX IF NOT EXISTS idx_tm_course_proposals_session ON tm_course_proposals(session_id, created_at);

    CREATE TABLE IF NOT EXISTS tm_deleted_sessions (
      session_id TEXT PRIMARY KEY,
      deleted_at REAL NOT NULL
    );

    -- The learner's draft-card choices (checked / unchecked candidate materials).
    CREATE TABLE IF NOT EXISTS tm_course_draft_choices (
      path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
      candidate_id TEXT NOT NULL,
      checked INTEGER NOT NULL,
      updated_at REAL NOT NULL,
      PRIMARY KEY (path_id, candidate_id)
    );

    -- Cached JEV yes-probabilities of the draft's recommendation questions.
    CREATE TABLE IF NOT EXISTS tm_course_draft_jev (
      path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
      question_key TEXT NOT NULL,
      p REAL NOT NULL,
      asked_at REAL NOT NULL,
      PRIMARY KEY (path_id, question_key)
    );

    -- Append-only draft history. ``summary`` is the
    -- learner-facing line the conversation keeps (AI versions leave it empty and the page counts
    -- their changes from the snapshots); ``snapshot_json`` is the whole draft at that version
    -- (name, outline, attached materials) so an old version can be viewed read-only and restored.
    CREATE TABLE IF NOT EXISTS tm_course_draft_versions (
      path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
      version INTEGER NOT NULL,
      author TEXT NOT NULL CHECK (author IN ('ai','user')),
      summary TEXT NOT NULL DEFAULT '',
      snapshot_json TEXT NOT NULL,
      created_at REAL NOT NULL,
      change_kind TEXT,
      PRIMARY KEY (path_id, version)
    );
    """

    @classmethod
    def ensure(cls, conn: sqlite3.Connection) -> None:
        """Create the course tables and record both migration markers once (idempotent)."""
        conn.executescript(cls.DDL)
        now = time.time()
        cls.record(conn, cls.IDENTITY_MIGRATION, now)
        # Gates g13 and g16 expect this marker right after initialization.
        cls.record(conn, cls.BOOKREF_PIN_MIGRATION, now)
        columns = {
            str(row[1])
            for row in conn.execute("PRAGMA table_info(tm_course_draft_versions)").fetchall()
        }
        if "change_kind" not in columns:
            conn.execute("ALTER TABLE tm_course_draft_versions ADD COLUMN change_kind TEXT")

    @classmethod
    def record(cls, conn: sqlite3.Connection, marker: str, now: float | None = None) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO mastery_schema_migrations(name, applied_at) VALUES (?, ?)",
            (marker, time.time() if now is None else now),
        )

    @classmethod
    def applied(cls, conn: sqlite3.Connection, marker: str) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM mastery_schema_migrations WHERE name = ?", (marker,)
            ).fetchone()
            is not None
        )

    @classmethod
    def purge_session(cls, conn: sqlite3.Connection, session_id: str) -> None:
        CourseRepository(conn).delete_session_bindings(session_id)
        TeachingRepository(conn).purge_session(session_id)
        CourseRepository(conn).delete_session_proposals(session_id)
        CourseRepository(conn).mark_session_deleted(session_id)


class LearningDataSchema:
    """DDL, the derived view, the tm_turn_records columns and the error-tag seed (idempotent)."""

    MIGRATION = "tm_learning_data_v1"
    SEED_MIGRATION = "tm_error_tags_seed_v1"
    #: Rebuild ``tm_events`` once so its CHECK accepts ``turn_focus`` (SQLite cannot ALTER a CHECK).
    EVENTS_V2_MIGRATION = "tm_learning_events_v2"
    #: The state card is retired; drop its token table once.
    RETIRE_STATE_TOKENS_MIGRATION = "tm_retire_state_tokens_v1"
    SEED_FILE = Path(__file__).resolve().parent / "tm_error_tags.v1.json"
    TABLES: ClassVar[tuple[str, ...]] = (
        "tm_events",
        "tm_attempt_meta",
        "tm_misconceptions",
        "tm_misconception_evidence",
        "tm_error_tags",
        "tm_kp_facets",
        "tm_notation",
        "tm_answer_exposures",
    )
    VIEW = "tm_events_effective"
    TURN_RECORD_COLUMNS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("events_count", "INTEGER NOT NULL DEFAULT 0"),
        ("rejected_count", "INTEGER NOT NULL DEFAULT 0"),
        (
            "ingest_status",
            "TEXT NOT NULL DEFAULT 'none' CHECK (ingest_status IN ('ok','partial','failed','none'))",
        ),
        ("ingest_error", "TEXT NOT NULL DEFAULT ''"),
    )

    @classmethod
    def ddl(cls) -> str:
        vocab = LearningDataVocabulary
        event_types = vocab.sql_list(vocab.stored_event_types())
        phases = vocab.sql_list(vocab.PHASES)
        facets = vocab.sql_list(tuple(vocab.FACETS))
        # '' is accepted beside the four reasons: a lost cascade is reset to ''.
        void_reasons = vocab.sql_list(("",) + vocab.VOID_REASONS)
        exposure_kinds = vocab.sql_list(vocab.EXPOSURE_KINDS)
        return f"""
        CREATE TABLE IF NOT EXISTS tm_error_tags (
          code TEXT PRIMARY KEY,
          layer TEXT NOT NULL CHECK (layer IN ('L1','L2','monitor','facet')),
          facet TEXT NOT NULL DEFAULT '',
          label_zh TEXT NOT NULL DEFAULT '',
          definition TEXT NOT NULL DEFAULT '',
          example TEXT NOT NULL DEFAULT '',
          parent_code TEXT NOT NULL DEFAULT '',
          source TEXT NOT NULL DEFAULT '',
          skill_ref TEXT NOT NULL DEFAULT '',
          active INTEGER NOT NULL DEFAULT 1,
          dict_version TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS tm_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_id TEXT NOT NULL UNIQUE,
          schema TEXT NOT NULL,
          producer TEXT NOT NULL CHECK (producer IN ('tm','dt')),
          user_id TEXT NOT NULL DEFAULT '',
          workspace_id TEXT NOT NULL DEFAULT '',
          course_id TEXT NOT NULL DEFAULT '',
          path_id TEXT NOT NULL DEFAULT '',
          binding_id TEXT NOT NULL DEFAULT '',
          session_id TEXT NOT NULL DEFAULT '',
          turn_id TEXT NOT NULL,
          seq INTEGER NOT NULL,
          task_id TEXT,
          kp_id TEXT,
          phase TEXT DEFAULT '' CHECK (phase IN ({phases})),
          move TEXT DEFAULT '',
          move_subtype TEXT DEFAULT '',
          move_vocab_version TEXT DEFAULT '',
          step_index INTEGER,
          facet TEXT DEFAULT '' CHECK (facet IN ('', {facets})),
          support_level INTEGER,
          event_type TEXT NOT NULL CHECK (event_type IN ({event_types})),
          payload_json TEXT DEFAULT '{{}}',
          validator_failures_json TEXT,
          template_fallback INTEGER,
          voided INTEGER NOT NULL DEFAULT 0,
          void_reason TEXT CHECK (void_reason IN ({void_reasons})),
          voided_by_turn_id TEXT,
          supersede_keep INTEGER NOT NULL DEFAULT 0,
          created_at REAL,
          ingested_at REAL,
          UNIQUE (turn_id, seq)
        );
        CREATE INDEX IF NOT EXISTS idx_tm_events_session ON tm_events(session_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_tm_events_turn ON tm_events(turn_id);
        CREATE INDEX IF NOT EXISTS idx_tm_events_binding ON tm_events(binding_id);
        CREATE INDEX IF NOT EXISTS idx_tm_events_course_kp ON tm_events(course_id, kp_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_tm_events_live_course_kp
          ON tm_events(course_id, kp_id, created_at) WHERE voided = 0;

        -- Skipped bank cards are rows too (attempt_index and independent NULL): consumers counting attempts
        -- must filter attempt_index IS NOT NULL.
        CREATE TABLE IF NOT EXISTS tm_attempt_meta (
          attempt_ref TEXT PRIMARY KEY,
          path_id TEXT NOT NULL DEFAULT '',
          kp_id TEXT NOT NULL DEFAULT '',
          session_id TEXT NOT NULL DEFAULT '',
          turn_id TEXT NOT NULL DEFAULT '',
          binding_id TEXT NOT NULL DEFAULT '',
          course_id TEXT NOT NULL DEFAULT '',
          question_id TEXT NOT NULL DEFAULT '',
          interaction_id TEXT NOT NULL DEFAULT '',
          independent INTEGER,
          attempt_index INTEGER,
          closed_book INTEGER,
          answer_status TEXT DEFAULT '' CHECK (answer_status IN ('official','in_book','none','')),
          verifiability TEXT DEFAULT '' CHECK (verifiability IN ('V1','V2','V3','')),
          question_snapshot_json TEXT,
          exercise_id TEXT,
          learner_confidence REAL,
          unsure_flag INTEGER,
          self_revised INTEGER,
          created_at REAL
        );
        CREATE INDEX IF NOT EXISTS idx_tm_attempt_meta_binding ON tm_attempt_meta(binding_id);
        CREATE INDEX IF NOT EXISTS idx_tm_attempt_meta_path_kp ON tm_attempt_meta(path_id, kp_id);

        CREATE TABLE IF NOT EXISTS tm_misconceptions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id TEXT NOT NULL DEFAULT '',
          course_id TEXT NOT NULL DEFAULT '',
          path_id TEXT NOT NULL DEFAULT '',
          kp_id TEXT NOT NULL DEFAULT '',
          error_code TEXT REFERENCES tm_error_tags(code),
          statement TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'suspected'
            CHECK (status IN ('suspected','active','transitional','stable')),
          first_event_id TEXT,
          last_event_id TEXT,
          evidence_count INTEGER NOT NULL DEFAULT 0,
          alternatives_json TEXT NOT NULL DEFAULT '[]',
          valid_context TEXT NOT NULL DEFAULT '',
          relapse_count INTEGER NOT NULL DEFAULT 0,
          context_count INTEGER NOT NULL DEFAULT 0,
          last_delayed_check_at REAL,
          needs_recompute INTEGER NOT NULL DEFAULT 0,
          updated_at REAL,
          UNIQUE (course_id, kp_id, error_code)
        );

        CREATE TABLE IF NOT EXISTS tm_misconception_evidence (
          misconception_id INTEGER NOT NULL REFERENCES tm_misconceptions(id),
          event_id TEXT NOT NULL,
          role TEXT NOT NULL CHECK (role IN ('support','counter')),
          source TEXT NOT NULL CHECK (source IN ('self_report','inference')),
          context_key TEXT NOT NULL DEFAULT '',
          created_at REAL,
          PRIMARY KEY (misconception_id, event_id)
        );
        CREATE INDEX IF NOT EXISTS idx_tm_misconception_evidence_event
          ON tm_misconception_evidence(event_id);

        CREATE TABLE IF NOT EXISTS tm_kp_facets (
          path_id TEXT NOT NULL,
          kp_id TEXT NOT NULL,
          facet TEXT NOT NULL CHECK (facet IN ({facets})),
          source TEXT NOT NULL CHECK (source IN ('jev','user','outline','migration')),
          confidence REAL,
          created_at REAL,
          PRIMARY KEY (path_id, kp_id, facet)
        );

        CREATE TABLE IF NOT EXISTS tm_notation (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          course_id TEXT NOT NULL DEFAULT '',
          binding_id TEXT NOT NULL DEFAULT '',
          topic TEXT NOT NULL DEFAULT '',
          kind TEXT NOT NULL CHECK (kind IN ('symbol','term')),
          symbol TEXT NOT NULL DEFAULT '',
          meaning TEXT NOT NULL DEFAULT '',
          term_zh TEXT NOT NULL DEFAULT '',
          term_en TEXT NOT NULL DEFAULT '',
          norm_key TEXT NOT NULL,
          source_book TEXT NOT NULL DEFAULT '',
          first_event_id TEXT,
          first_turn_id TEXT,
          last_used_at REAL,
          voided INTEGER NOT NULL DEFAULT 0,
          void_reason TEXT CHECK (void_reason IN ({void_reasons}))
        );
        CREATE UNIQUE INDEX IF NOT EXISTS uq_tm_notation_live
          ON tm_notation(course_id, kind, norm_key) WHERE voided = 0;
        CREATE INDEX IF NOT EXISTS idx_tm_notation_first_event ON tm_notation(first_event_id);
        CREATE INDEX IF NOT EXISTS idx_tm_notation_binding ON tm_notation(binding_id);
        -- The void cascade looks rows up by the turn that first introduced them.
        CREATE INDEX IF NOT EXISTS idx_tm_notation_first_turn ON tm_notation(first_turn_id);

        -- Answers the learner has seen. Facts, written at ingest whatever the turn's outcome and
        -- never voided: no failed, cancelled or superseded turn handling touches this table.
        CREATE TABLE IF NOT EXISTS tm_answer_exposures (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          event_id TEXT NOT NULL,
          kind TEXT NOT NULL CHECK (kind IN ({exposure_kinds})),
          exercise_id TEXT NOT NULL DEFAULT '',
          document_id TEXT NOT NULL DEFAULT '',
          chapter_key TEXT NOT NULL DEFAULT '',
          user_id TEXT NOT NULL DEFAULT '',
          workspace_id TEXT NOT NULL DEFAULT '',
          course_id TEXT NOT NULL DEFAULT '',
          path_id TEXT NOT NULL DEFAULT '',
          session_id TEXT NOT NULL DEFAULT '',
          turn_id TEXT NOT NULL DEFAULT '',
          created_at REAL,
          UNIQUE (event_id, kind, exercise_id, document_id, chapter_key)
        );
        CREATE INDEX IF NOT EXISTS idx_tm_answer_exposures_user ON tm_answer_exposures(user_id, kind);

        -- Effective events: materialized marks first, the turn record as the fallback. A turn
        -- record that no longer exists (deleted conversation) leaves its events effective.
        -- Recreated on every ensure so columns added later to tm_events appear in it.
        DROP VIEW IF EXISTS tm_events_effective;
        CREATE VIEW tm_events_effective AS
          SELECT e.* FROM tm_events AS e
          LEFT JOIN tm_turn_records AS t ON t.turn_id = e.turn_id
          WHERE e.voided = 0
            AND NOT (COALESCE(t.status, '') = 'superseded' AND e.supersede_keep = 0);
        """

    @staticmethod
    def require_document_ids(conn: sqlite3.Connection) -> None:
        """Refuse legacy references before schema initialization can write anything."""
        columns = {row[1] for row in conn.execute("PRAGMA table_info(tm_answer_exposures)")}
        if "document_key" in columns:
            raise RuntimeError(
                "Learning material references require the coordinated document id migration; "
                "back up and migrate the learning store before opening it."
            )

    @classmethod
    def ensure(cls, conn: sqlite3.Connection) -> None:
        """Create the tables, the view and the turn-record columns; seed the dictionary once."""
        cls.require_document_ids(conn)
        cls._extend_turn_records(conn)
        conn.executescript(cls.ddl())
        cls._migrate_event_types_v2(conn)
        cls._record(conn, cls.MIGRATION)
        if not cls._applied(conn, cls.RETIRE_STATE_TOKENS_MIGRATION):
            conn.execute("DROP TABLE IF EXISTS tm_turn_state_tokens")
            cls._record(conn, cls.RETIRE_STATE_TOKENS_MIGRATION)
        if not cls._applied(conn, cls.SEED_MIGRATION):
            cls.upsert_seed(conn)
            cls._record(conn, cls.SEED_MIGRATION)

    @classmethod
    def _migrate_event_types_v2(cls, conn: sqlite3.Connection) -> None:
        """A pre-v2 ``tm_events`` CHECK rejects ``turn_focus``; rebuild the table once, keeping rows.

        The column list is unchanged (the removed v1 envelope fields stay as storage for historical rows),
        so ``SELECT *`` copies every row. The new CHECK still accepts the removed v1 types for that history.
        """
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tm_events'"
        ).fetchone()
        if row is None or "'turn_focus'" in str(row[0]):
            return
        for index in (
            "idx_tm_events_session",
            "idx_tm_events_turn",
            "idx_tm_events_binding",
            "idx_tm_events_course_kp",
            "idx_tm_events_live_course_kp",
        ):
            conn.execute(f"DROP INDEX IF EXISTS {index}")
        conn.execute("ALTER TABLE tm_events RENAME TO tm_events_legacy_v1")
        conn.executescript(cls.ddl())
        conn.execute("INSERT INTO tm_events SELECT * FROM tm_events_legacy_v1")
        conn.execute("DROP TABLE tm_events_legacy_v1")
        cls._record(conn, cls.EVENTS_V2_MIGRATION)

    @classmethod
    def _extend_turn_records(cls, conn: sqlite3.Connection) -> None:
        present = {str(row[1]) for row in conn.execute("PRAGMA table_info(tm_turn_records)")}
        for name, definition in cls.TURN_RECORD_COLUMNS:
            if name not in present:
                try:
                    conn.execute(f"ALTER TABLE tm_turn_records ADD COLUMN {name} {definition}")
                except sqlite3.OperationalError as exc:
                    # Another process added it between PRAGMA table_info and ALTER.
                    if "duplicate column name" not in str(exc).lower():
                        raise

    @classmethod
    def seed(cls) -> dict[str, Any]:
        return json.loads(cls.SEED_FILE.read_text(encoding="utf-8"))

    @classmethod
    def upsert_seed(cls, conn: sqlite3.Connection) -> int:
        return TeachingRepository(conn).upsert_error_tag_seed(cls.seed())

    @staticmethod
    def _record(conn: sqlite3.Connection, marker: str) -> None:
        conn.execute(
            "INSERT OR IGNORE INTO mastery_schema_migrations(name, applied_at) VALUES (?, ?)",
            (marker, time.time()),
        )

    @staticmethod
    def _applied(conn: sqlite3.Connection, marker: str) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM mastery_schema_migrations WHERE name = ?", (marker,)
            ).fetchone()
            is not None
        )


_migration_lock = threading.RLock()
_V1_DB_NAME = "mastery.sqlite3"
_V2_DIR_NAME = "mastery"
_ARCHIVE_DIR_NAME = "archive"
_MANIFEST_NAME = "migration.json"
_LOCK_NAME = ".mastery-v2-migration.lock"
_STAGING_NAME = ".v1-migration-in-progress"
_COUNTED_TABLES = (
    "mastery_paths",
    "mastery_path_sessions",
    "mastery_events",
    "mastery_interactions",
    "mastery_path_leases",
)


class _WorkspaceMigration:
    @classmethod
    def _sha256(cls, path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    @classmethod
    def _checkpoint_database(cls, path: Path) -> None:
        """Fold a V1 WAL into the database before taking the archive copy."""

        if not path.exists():
            logger.debug("Mastery migration checkpoint skipped: database missing path=%s", path)
            return
        conn = sqlite3.connect(path, timeout=30.0)
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            conn.commit()
        finally:
            conn.close()

    @classmethod
    def _row_counts(cls, path: Path) -> dict[str, int]:
        if not path.exists():
            return {}
        uri = f"file:{quote(path.resolve().as_posix(), safe='/')}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            existing = {
                str(row[0])
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            return {
                table: int(
                    conn.execute(
                        f'SELECT COUNT(*) FROM "{table}"'  # nosec B608 - a table constant
                    ).fetchone()[0]
                )
                for table in _COUNTED_TABLES
                if table in existing
            }
        finally:
            conn.close()

    @classmethod
    def _copy_atomic(cls, source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex}"
        try:
            shutil.copy2(source, temp)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)

    @classmethod
    def _unique_archive_dir(cls, archive_root: Path) -> Path:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        candidate = archive_root / f"v1-{stamp}"
        suffix = 1
        while candidate.exists():
            candidate = archive_root / f"v1-{stamp}-{suffix}"
            suffix += 1
        return candidate

    @classmethod
    @contextmanager
    def _process_lock(cls, root: Path):
        """Serialize migration across app/server processes, not just threads."""

        root.mkdir(parents=True, exist_ok=True)
        lock_path = root / _LOCK_NAME
        with lock_path.open("a+b") as handle:
            if sys.platform == "win32":  # pragma: no cover - exercised by Windows builds
                import msvcrt

                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    @classmethod
    def _copy_json_archive(cls, source: Path, archive_json_root: Path) -> None:
        """Archive a live JSON without overwriting an older lazy-import copy."""

        archive_json_root.mkdir(parents=True, exist_ok=True)
        target = archive_json_root / source.name
        if target.exists() and cls._sha256(target) != cls._sha256(source):
            target = archive_json_root / "live" / source.name
            logger.info(
                "Mastery migration preserved conflicting legacy JSON source=%s target=%s",
                source,
                target,
            )
        if not target.exists():
            cls._copy_atomic(source, target)
            logger.info(
                "Mastery migration archived legacy JSON source=%s target=%s", source, target
            )
        else:
            logger.debug("Mastery migration JSON archive already exists target=%s", target)

    @classmethod
    def _finish_staging_archive(cls, archive_root: Path, staging: Path) -> None:
        if not staging.exists():
            logger.debug("Mastery migration finalization skipped: staging directory missing")
            return
        final_dir = cls._unique_archive_dir(archive_root)
        os.replace(staging, final_dir)
        logger.info("Mastery migration archive finalized target=%s", final_dir)

    @classmethod
    def mastery_v2_root(cls, learning_root: Path) -> Path:
        """Where the V2 store lives under *learning_root*, creating nothing.

        Split out of the migration so a caller can ask "is there a mastery store
        at all?" without running one. :func:`prepare_mastery_v2_root` is the only
        thing allowed to create or move files.
        """

        return Path(learning_root) / _V2_DIR_NAME

    @classmethod
    def _prepare_mastery_v2_root(cls, learning_root: Path) -> Path:
        """Return the V2 store root, archiving/copying a V1 workspace once.

        The migration owns a process lock and a deterministic staging archive.
        Consequently a crash can leave both the source and target in place; the
        next startup resumes idempotently instead of trusting a partially-created
        V2 directory.  Finalized archives are never enumerated or read.
        """

        root = Path(learning_root)
        v2_root = cls.mastery_v2_root(root)
        v2_db = v2_root / _V1_DB_NAME

        with _migration_lock:
            # Refuse path-based learning records before the workspace migration
            # can checkpoint, archive, or remove any existing database.
            for candidate in (
                root / _V1_DB_NAME,
                v2_db,
                root / _ARCHIVE_DIR_NAME / _STAGING_NAME / _V1_DB_NAME,
            ):
                if candidate.is_file():
                    uri = f"file:{quote(candidate.resolve().as_posix(), safe='/')}?mode=ro"
                    connection = sqlite3.connect(uri, uri=True)
                    try:
                        LearningDataSchema.require_document_ids(connection)
                    finally:
                        connection.close()
            with cls._process_lock(root):
                # Another process may have published a database while this
                # process was waiting for the migration lock.
                for candidate in (
                    root / _V1_DB_NAME,
                    v2_db,
                    root / _ARCHIVE_DIR_NAME / _STAGING_NAME / _V1_DB_NAME,
                ):
                    if candidate.is_file():
                        uri = f"file:{quote(candidate.resolve().as_posix(), safe='/')}?mode=ro"
                        connection = sqlite3.connect(uri, uri=True)
                        try:
                            LearningDataSchema.require_document_ids(connection)
                        finally:
                            connection.close()
                legacy_db = root / _V1_DB_NAME
                legacy_json_dir = root / ".legacy"
                live_json = sorted(path for path in root.glob("*.json") if path.is_file())
                has_legacy_json = legacy_json_dir.is_dir() and any(
                    path.is_file() for path in legacy_json_dir.rglob("*")
                )
                archive_root = root / _ARCHIVE_DIR_NAME
                staging = archive_root / _STAGING_NAME
                has_v1_artifacts = legacy_db.exists() or has_legacy_json or bool(live_json)

                if not has_v1_artifacts and not staging.exists():
                    v2_root.mkdir(parents=True, exist_ok=True)
                    logger.debug("Mastery migration skipped: no V1 artifacts source=%s", root)
                    return v2_root

                archive_root.mkdir(parents=True, exist_ok=True)
                if staging.exists():
                    logger.info("Mastery migration resuming staged run source=%s", root)
                else:
                    logger.info("Mastery migration starting source=%s target=%s", root, v2_root)
                staging.mkdir(parents=True, exist_ok=True)
                started_at = time.time()
                archived_db = staging / _V1_DB_NAME

                if legacy_db.exists() and not archived_db.exists():
                    cls._checkpoint_database(legacy_db)
                    cls._copy_atomic(legacy_db, archived_db)
                    logger.info(
                        "Mastery migration archived V1 database source=%s target=%s",
                        legacy_db,
                        archived_db,
                    )
                if not v2_db.exists() and archived_db.exists():
                    cls._copy_atomic(archived_db, v2_db)
                    logger.info(
                        "Mastery migration seeded V2 database source=%s target=%s",
                        archived_db,
                        v2_db,
                    )
                else:
                    v2_root.mkdir(parents=True, exist_ok=True)
                    logger.debug("Mastery migration retained existing V2 database target=%s", v2_db)

                archive_json_dir = staging / "legacy-json"
                if has_legacy_json:
                    shutil.copytree(
                        legacy_json_dir,
                        archive_json_dir,
                        dirs_exist_ok=True,
                    )
                    logger.info(
                        "Mastery migration archived lazy-import JSON source=%s target=%s",
                        legacy_json_dir,
                        archive_json_dir,
                    )

                # Import directly through the store boundary so migration never
                # duplicates the schema or aggregate serialization rules.  Each
                # source is archived before it is read into V2 and remains live
                # until every import and the manifest have committed.
                if live_json:
                    from deeptutor.learning.storage import LearningStore

                    target_store = LearningStore(root=v2_root)
                    for source in live_json:
                        cls._copy_json_archive(source, archive_json_dir)
                        imported = target_store.import_legacy_json(source, archive=False)
                        outcome = "imported" if imported else "skipped_or_quarantined"
                        logger.info(
                            "Mastery migration processed live JSON source=%s outcome=%s",
                            source,
                            outcome,
                        )

                legacy_json_count = (
                    sum(1 for path in archive_json_dir.rglob("*") if path.is_file())
                    if archive_json_dir.exists()
                    else 0
                )
                manifest = {
                    "format_version": 2,
                    "migration": "mastery-path-v1-to-v2",
                    "migrated_at": started_at,
                    "source": str(root),
                    "target": str(v2_root),
                    "database_sha256": cls._sha256(archived_db) if archived_db.exists() else "",
                    "row_counts": cls._row_counts(v2_db),
                    "legacy_json_count": legacy_json_count,
                }
                atomic_write_text(
                    staging / _MANIFEST_NAME,
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                )
                logger.info(
                    "Mastery migration manifest written path=%s row_counts=%s legacy_json_count=%d",
                    staging / _MANIFEST_NAME,
                    manifest["row_counts"],
                    legacy_json_count,
                )

                # Archive + target + manifest are durable. Remove only the exact
                # V1 artifacts, then atomically publish the completed archive.
                legacy_db.unlink(missing_ok=True)
                (root / f"{_V1_DB_NAME}-wal").unlink(missing_ok=True)
                (root / f"{_V1_DB_NAME}-shm").unlink(missing_ok=True)
                for source in live_json:
                    source.unlink(missing_ok=True)
                if legacy_json_dir.exists():
                    shutil.rmtree(legacy_json_dir)
                from deeptutor.learning import migration

                migration._finish_staging_archive(archive_root, staging)
                logger.info("Mastery migration completed source=%s target=%s", root, v2_root)
                return v2_root

    @classmethod
    def prepare_mastery_v2_root(cls, learning_root: Path) -> Path:
        """Return the V2 store root and log any migration crash before re-raising."""

        try:
            return cls._prepare_mastery_v2_root(learning_root)
        except Exception:
            logger.exception("Mastery migration failed source=%s", learning_root)
            raise


mastery_v2_root = _WorkspaceMigration.mastery_v2_root
prepare_mastery_v2_root = _WorkspaceMigration.prepare_mastery_v2_root
