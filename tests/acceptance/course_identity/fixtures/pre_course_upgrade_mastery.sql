BEGIN TRANSACTION;
CREATE TABLE mastery_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        revision INTEGER NOT NULL,
                        event_type TEXT NOT NULL,
                        payload_json TEXT NOT NULL DEFAULT '{}',
                        session_id TEXT NOT NULL DEFAULT '',
                        turn_id TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL
                    );
INSERT INTO "mastery_events" VALUES(1,'legacy-path',1,'path.created','{}','','',1794544441.9501736);
CREATE TABLE mastery_interactions (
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
CREATE TABLE mastery_learning_evidence (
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
CREATE TABLE mastery_path_leases (
                        path_id TEXT PRIMARY KEY REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        session_id TEXT NOT NULL,
                        turn_id TEXT NOT NULL UNIQUE,
                        acquired_at REAL NOT NULL
                    );
CREATE TABLE mastery_path_sessions (
                        path_id TEXT NOT NULL REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        session_id TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        last_seen_at REAL NOT NULL,
                        PRIMARY KEY(path_id, session_id)
                    );
INSERT INTO "mastery_path_sessions" VALUES('legacy-path','sess-legacy',1794544441.964747,1794544441.964747);
CREATE TABLE mastery_paths (
                        path_id TEXT PRIMARY KEY,
                        state_json TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        owner_session_id TEXT NOT NULL DEFAULT ''
                    );
INSERT INTO "mastery_paths" VALUES('legacy-path','{"book_id": "legacy-path", "learner_profile": null, "name": "", "diagnostic": null, "modules": [{"id": "m1", "name": "第一模块", "order": 0, "pass_threshold": 0.7, "objective": "", "knowledge_points": [{"id": "kp1", "name": "向量空间", "type": "memory", "module_id": "m1", "prerequisite_ids": [], "topic_source_ids": [], "required_visual_tasks": []}]}], "current_module_id": "", "current_stage": "diagnostic", "current_kp_index": 0, "mastery_levels": {}, "qualitative_mastery": {}, "knowledge_types": {}, "lesson_evidence": {}, "assessment_evidence": {}, "source_grounded": false, "source_exposures": [], "quiz_attempts": [], "error_records": [], "learning_evidence": [], "desired_retention": 0.9, "review_strategy": null, "repetition_states": {}, "review_queue": [], "learner_mastery_overrides": {}, "deferred_objectives": {}, "explained_objectives": {}, "pending_question": null, "feynman_retries": {}, "feynman_explanations": {}, "stage_failure_counts": {}, "stage_failure_notes": {}, "version": 1, "created_at": 1794544441.9500468, "updated_at": 1794544441.9501736}',1,1794544441.9500468,1794544441.9501736,'');
CREATE TABLE mastery_review_strategies (
                        template_id TEXT PRIMARY KEY,
                        strategy_json TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );
CREATE TABLE mastery_schema_migrations (
                        name TEXT PRIMARY KEY,
                        applied_at REAL NOT NULL
                    );
INSERT INTO "mastery_schema_migrations" VALUES('learning_evidence_projection_v1',1794544441.9479959);
CREATE TABLE mastery_topic_meta (
                        path_id TEXT PRIMARY KEY REFERENCES mastery_paths(path_id) ON DELETE CASCADE,
                        goal TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        emoji TEXT NOT NULL DEFAULT '🧭',
                        map_seed INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    );
CREATE TABLE mastery_topic_sources (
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
CREATE INDEX idx_mastery_sessions_session
                        ON mastery_path_sessions(session_id, last_seen_at DESC);
CREATE INDEX idx_mastery_interactions_path
                        ON mastery_interactions(path_id, created_at DESC);
CREATE UNIQUE INDEX uq_mastery_one_active_interaction
                        ON mastery_interactions(path_id)
                        WHERE status IN ('registered', 'awaiting_input', 'answered');
CREATE INDEX idx_mastery_events_path_revision
                        ON mastery_events(path_id, revision, id);
CREATE INDEX idx_mastery_evidence_kp_time
                        ON mastery_learning_evidence(path_id, knowledge_point_id, timestamp DESC);
CREATE INDEX idx_mastery_topic_sources_path
                        ON mastery_topic_sources(path_id, position);
CREATE INDEX idx_mastery_review_strategies_created
                        ON mastery_review_strategies(created_at DESC);
CREATE UNIQUE INDEX idx_mastery_sessions_membership
                ON mastery_path_sessions(session_id)
            ;
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('mastery_events',1);
COMMIT;
