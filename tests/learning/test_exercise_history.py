"""The learner's exercise history, split for the book-exercise picker.

Real SQLite through ``LearningStore``; no book text, no network, no personal data.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from typing import Any

from deeptutor.learning.book_exercise import ExerciseHistory
from deeptutor.learning.learning_data import LearningDataStore
from deeptutor.learning.models import LearningProgress, QuizAttempt
from deeptutor.learning.storage import LearningStore


def _store(tmp_path: Any) -> LearningStore:
    return LearningStore(root=tmp_path)


def _attempt(
    conn: Any,
    ref: str,
    *,
    exercise_id: str,
    created_at: float = 10.0,
    path_id: str = "path-a",
    attempt_index: int | None = 1,
) -> None:
    conn.execute(
        """
        INSERT INTO tm_attempt_meta (
            attempt_ref, path_id, turn_id, question_id, interaction_id,
            attempt_index, exercise_id, created_at
        ) VALUES (?, ?, 'turn', 'question', 'interaction', ?, ?, ?)
        """,
        (ref, path_id, attempt_index, exercise_id, created_at),
    )


def _exposure(
    conn: Any,
    event_id: str,
    kind: str,
    *,
    exercise_id: str = "",
    document_key: str = "",
    chapter_key: str = "",
    user_id: str = "alice",
) -> None:
    conn.execute(
        """
        INSERT INTO tm_answer_exposures (
            event_id, kind, exercise_id, document_key, chapter_key, user_id
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (event_id, kind, exercise_id, document_key, chapter_key, user_id),
    )


class TestExerciseHistory:
    def test_attempts_count_however_voided_are_path_scoped_and_keep_the_last_time(self, tmp_path):
        store = _store(tmp_path)
        progress = LearningProgress(book_id="path-a", name="SYNTH path")
        progress.quiz_attempts = [
            QuizAttempt(
                question_id="q-voided",
                knowledge_point_id="kp1",
                is_correct=False,
                voided=True,
                exercise_id="ex-voided-elsewhere",
            )
        ]
        store.save(progress)
        with store._connect() as conn:
            _attempt(conn, "a1", exercise_id="ex-old", created_at=10.0)
            _attempt(conn, "a2", exercise_id="ex-old", created_at=30.0)
            # A voided attempt is not a new question: its row still counts (seen_exercise_ids agrees).
            _attempt(conn, "a3", exercise_id="ex-voided-elsewhere", created_at=20.0)
            _attempt(conn, "a4", exercise_id="ex-other-path", created_at=5.0, path_id="path-b")
            _attempt(conn, "a5", exercise_id="", created_at=99.0)
            _attempt(
                conn,
                "s1",
                exercise_id="ex-skip",
                created_at=15.0,
                attempt_index=None,
            )
            history = LearningDataStore.exercise_history(conn, user_id="alice", path_id="path-a")

        assert isinstance(history, ExerciseHistory)
        assert history.attempted == {"ex-old": 30.0, "ex-voided-elsewhere": 20.0}
        assert history.skipped == {"ex-skip"}

    def test_answer_exposures_are_per_user_and_span_paths(self, tmp_path):
        store = _store(tmp_path)
        with store._connect() as conn:
            _exposure(conn, "e1", "answer_shown", exercise_id="ex-shown", user_id="alice")
            _exposure(conn, "e2", "answer_shown", exercise_id="ex-other-user", user_id="bob")
            _exposure(
                conn,
                "e3",
                "chapter_answers_seen",
                document_key="doc-book",
                chapter_key="1",
                user_id="alice",
            )
            _exposure(
                conn,
                "e4",
                "chapter_answers_seen",
                document_key="doc-bob",
                chapter_key="1",
                user_id="bob",
            )
            history = LearningDataStore.exercise_history(conn, user_id="alice", path_id="path-a")

        assert history.answer_shown == {"ex-shown"}
        assert history.answers_seen_chapters == {("doc-book", "1")}
        assert history.attempted == {}
        assert history.skipped == frozenset()

    def test_an_empty_path_has_no_attempts_or_skips_but_keeps_answer_exposures(self, tmp_path):
        store = _store(tmp_path)
        with store._connect() as conn:
            _attempt(conn, "a1", exercise_id="ex-attempt")
            _attempt(conn, "s1", exercise_id="ex-skip", attempt_index=None)
            _exposure(conn, "e1", "answer_shown", exercise_id="ex-shown", user_id="alice")
            history = LearningDataStore.exercise_history(conn, user_id="alice", path_id="")

        assert history.attempted == {}
        assert history.skipped == frozenset()
        assert history.answer_shown == {"ex-shown"}


class TestSkippedExerciseIds:
    def test_only_skip_rows_on_the_path_count(self, tmp_path):
        store = _store(tmp_path)
        with store._connect() as conn:
            _attempt(conn, "a1", exercise_id="ex-attempt")
            _attempt(conn, "s1", exercise_id="ex-skip", attempt_index=None)
            _attempt(conn, "s2", exercise_id="", attempt_index=None)
            _attempt(conn, "s3", exercise_id="ex-other-path", path_id="path-b", attempt_index=None)

            assert LearningDataStore.skipped_exercise_ids(conn, path_id="path-a") == {"ex-skip"}
            assert LearningDataStore.skipped_exercise_ids(conn, path_id="") == set()
