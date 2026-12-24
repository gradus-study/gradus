"""Question-bank behaviour beyond the frozen acceptance gates: gradability on the card, solution choice, re-import
safety, validation, chapter prefixes, visibility details and ordering."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import closing
import logging
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from deeptutor.access import knowledge as knowledge_access
from deeptutor.core.errors import AccessError
from deeptutor.learning.qbank.service import QuestionBankService, SelectQuery, to_pending_question
from deeptutor.learning.qbank.store import QuestionBankStore, item_id_for, solution_id_for
from tests.acceptance.question_bank.harness import SRC_A, SRC_B, add_source, item, solution


@pytest.fixture(autouse=True)
def _open_knowledge(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(knowledge_access, "resolve_kb", lambda *_a, **_k: object())


def _store(tmp_path: Path) -> QuestionBankStore:
    return QuestionBankStore(tmp_path / "qb" / "qb.sqlite3")


def _rows(store: QuestionBankStore, sql: str, params: tuple = ()) -> list[Any]:
    with closing(sqlite3.connect(str(store.path))) as conn:
        return conn.execute(sql, params).fetchall()


def _select(store: QuestionBankStore, **kwargs: Any):
    kwargs.setdefault("limit", 50)
    return QuestionBankService(store).select(SelectQuery(**kwargs))


def _bank(tmp_path: Path) -> QuestionBankStore:
    store = _store(tmp_path)
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a")
    return store


# ---- gradability reaches the card -------------------------------------------------------------------------


def test_item_view_reports_gradable_and_the_card_is_practice_only_otherwise(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(
        SRC_A,
        [
            item("g", qtype="short", verifiability="V1"),
            item("v3", qtype="short", verifiability="V3"),
            item("nosol", qtype="short", verifiability="V1"),
        ],
        [solution("g"), solution("v3")],
    )
    views = {v.number_label: v for v in _select(store).items}
    assert views["g"].gradable is True
    assert views["v3"].gradable is False
    assert views["nosol"].gradable is False

    graded = to_pending_question(views["g"], store.get_solution(views["g"].item_id))
    assert "practice_only" not in graded.provenance
    assert to_pending_question(views["g"], None).provenance["practice_only"] is True
    assert to_pending_question(views["v3"], store.get_solution(views["v3"].item_id)).provenance["practice_only"] is True
    assert to_pending_question(views["nosol"], None).provenance["practice_only"] is True


def test_gradable_only_uses_the_view(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(
        SRC_A,
        [item("g", verifiability="V1"), item("v2", verifiability="V2")],
        [solution("g"), solution("v2")],
    )
    assert [v.number_label for v in _select(store, gradable_only=True).items] == ["g"]


# ---- get_solution -----------------------------------------------------------------------------------------


def test_get_solution_prefers_a_grading_basis_over_an_unverified_official_origin_order(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(
        SRC_A,
        [item("1")],
        [
            solution("1", origin="companion", verification="pending"),
            solution("1", origin="ai_generated", verification="verified", final="AI-VERIFIED"),
        ],
    )
    got = store.get_solution(item_id_for(SRC_A, "1"))
    assert got is not None and got["final_answer"] == "AI-VERIFIED"


def test_get_solution_official_beats_verified_ai_and_failed_is_never_returned(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(
        SRC_A,
        [item("1"), item("2")],
        [
            solution("1", origin="ai_generated", verification="verified", final="AI"),
            solution("1", origin="official", verification="pending", final="OFFICIAL"),
            solution("2", origin="official", verification="failed"),
        ],
    )
    assert store.get_solution(item_id_for(SRC_A, "1"))["final_answer"] == "OFFICIAL"
    assert store.get_solution(item_id_for(SRC_A, "2")) is None


def test_get_solution_falls_back_to_a_non_basis_solution(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(SRC_A, [item("1")], [solution("1", origin="ai_generated", verification="pending")])
    assert store.get_solution(item_id_for(SRC_A, "1"))["origin"] == "ai_generated"


# ---- schema decisions -------------------------------------------------------------------------------------


def test_solutions_from_two_third_party_refs_coexist_with_stable_ids(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    one = dict(solution("1", origin="third_party"), solution_ref="ws-1", final="W1")
    two = dict(solution("1", origin="third_party"), solution_ref="ws-2", final="W2")
    store.upsert_batch(SRC_A, [item("1")], [one, two])
    store.upsert_batch(SRC_A, [item("1")], [one, two])

    ids = {r[0] for r in _rows(store, "SELECT solution_id FROM qb_solutions")}
    item_id = item_id_for(SRC_A, "1")
    assert ids == {solution_id_for(item_id, "third_party", "ws-1"), solution_id_for(item_id, "third_party", "ws-2")}


def test_item_rows_record_the_item_id_version(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(SRC_A, [item("1")], [])
    assert _rows(store, "SELECT item_id_version FROM qb_items") == [(1,)]


def test_extensible_enums_are_validated_in_python_closed_sets_by_check(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    with pytest.raises(ValueError):
        store.upsert_batch(SRC_A, [item("1", qtype="riddle")], [])
    with pytest.raises(ValueError):
        store.add_source("x", name="SYNTH x", kind="newspaper")
    with pytest.raises(ValueError):
        store.upsert_batch(SRC_A, [item("1")], [solution("1", origin="oracle")])
    with pytest.raises(ValueError):
        store.upsert_batch(SRC_A, [item("1", status="gone")], [])
    ddl = " ".join(r[0] or "" for r in _rows(store, "SELECT sql FROM sqlite_master WHERE name IN ('qb_items','qb_sources','qb_solutions')"))
    assert "CHECK (qtype" not in ddl and "CHECK (kind" not in ddl and "CHECK (origin" not in ddl


def test_wal_and_foreign_keys(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    assert _rows(store, "PRAGMA journal_mode") == [("wal",)]
    with store._connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO qb_items (item_id, source_id, number_label, stem, qtype, verifiability, created_at, updated_at) "
                "VALUES ('x', 'no-such-source', '1', 's', 'short', 'V1', 0, 0)"
            )


# ---- re-import safety and validation ----------------------------------------------------------------------


def test_add_source_keeps_fields_it_is_not_given(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.add_source(SRC_A, name="SYNTH renamed", kind="textbook", attribution="SYNTH credit", enabled=True)
    store.add_source(SRC_A, name="SYNTH renamed again", kind="textbook")
    row = _rows(store, "SELECT name, enabled, kb_name, document_key, attribution FROM qb_sources")[0]
    assert row == ("SYNTH renamed again", 1, "kb-a", "doc-a", "SYNTH credit")


def test_new_source_starts_disabled(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.add_source("fresh", name="SYNTH fresh", kind="textbook")
    assert _rows(store, "SELECT enabled FROM qb_sources") == [(0,)]


def test_reimport_keeps_status_verification_and_curated_kp_labels(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    row = item("1", kp_labels=["imported"])
    store.upsert_batch(SRC_A, [row], [solution("1", origin="ai_generated", verification="verified")])
    item_id = item_id_for(SRC_A, "1")
    with store._connect() as conn:
        conn.execute("UPDATE qb_items SET status = 'retired' WHERE item_id = ?", (item_id,))
        conn.execute("INSERT INTO qb_item_kps (item_id, kp_label, origin) VALUES (?, 'curated', 'admin')", (item_id,))
        conn.commit()

    without_status = {k: v for k, v in row.items() if k != "status"}
    without_verification = {k: v for k, v in solution("1", origin="ai_generated").items() if k != "verification_status"}
    store.upsert_batch(SRC_A, [dict(without_status, kp_labels=["imported-2"])], [without_verification])

    assert _rows(store, "SELECT status FROM qb_items") == [("retired",)]
    assert _rows(store, "SELECT verification_status FROM qb_solutions") == [("verified",)]
    assert {r[0] for r in _rows(store, "SELECT kp_label FROM qb_item_kps")} == {"curated", "imported-2"}


def test_a_new_item_without_status_is_a_draft(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(SRC_A, [{k: v for k, v in item("1").items() if k != "status"}], [])
    assert _rows(store, "SELECT status FROM qb_items") == [("draft",)]


def test_upsert_batch_validates_before_writing(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    bad = {k: v for k, v in item("2").items() if k != "stem"}
    with pytest.raises(ValueError):
        store.upsert_batch(SRC_A, [item("1"), bad], [])
    assert _rows(store, "SELECT COUNT(*) FROM qb_items") == [(0,)]

    with pytest.raises(ValueError):
        store.upsert_batch(SRC_A, [item("1")], [solution("ghost")])
    assert _rows(store, "SELECT COUNT(*) FROM qb_items") == [(0,)]

    with pytest.raises(ValueError):
        store.upsert_batch("no-such-source", [item("1")], [])


def test_a_solution_may_belong_to_an_item_stored_earlier(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(SRC_A, [item("1")], [])
    store.upsert_batch(SRC_A, [], [solution("1")])
    assert _rows(store, "SELECT COUNT(*) FROM qb_solutions") == [(1,)]


def test_mark_stale_can_be_scoped_to_a_knowledge_base(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    add_source(store, SRC_B, kind="companion", kb_name="kb-b", document_key="doc-a")
    store.upsert_batch(SRC_A, [item("1", document_key="doc-a")], [])
    store.upsert_batch(SRC_B, [item("1", document_key="doc-a")], [])

    store.mark_stale("doc-a", "digest-2", kb_name="kb-b")

    status = dict(_rows(store, "SELECT source_id, status FROM qb_items"))
    assert status == {SRC_A: "active", SRC_B: "stale"}


# ---- select details ---------------------------------------------------------------------------------------


def test_chapter_prefix_does_not_bleed_into_longer_keys(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(
        SRC_A,
        [
            item("a", chapter_key="1", ordinal=1),
            item("b", chapter_key="1.2", ordinal=2),
            item("c", chapter_key="10", ordinal=3),
            item("d", chapter_key="11.1", ordinal=4),
        ],
        [],
    )
    assert {v.number_label for v in _select(store, chapter_keys=("1",)).items} == {"a", "b"}
    assert len(_select(store, chapter_keys=("",)).items) == 4
    assert len(_select(store, chapter_keys=()).items) == 4


def test_owner_bound_sources_are_not_selectable_yet(tmp_path: Path) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(SRC_A, [item("1")], [])
    store.add_source(SRC_A, name="SYNTH a", kind="textbook", enabled=True, owner_user_id="u-1")
    assert _select(store).reason == "qb_source_not_imported"


def test_resolver_failures_other_than_access_refusals_are_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    store = _bank(tmp_path)
    store.upsert_batch(SRC_A, [item("1")], [])

    def refuse(*_a: Any, **_k: Any) -> None:
        raise AccessError(status_code=403, detail="no")

    monkeypatch.setattr(knowledge_access, "resolve_kb", refuse)
    with caplog.at_level(logging.WARNING, logger="deeptutor.learning.qbank.service"):
        assert _select(store).items == []
    assert not caplog.records

    def explode(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(knowledge_access, "resolve_kb", explode)
    with caplog.at_level(logging.WARNING, logger="deeptutor.learning.qbank.service"):
        assert _select(store).items == []
    assert caplog.records


def test_book_order_groups_by_source_rank_then_chapter(tmp_path: Path) -> None:
    store = _store(tmp_path)
    add_source(store, "z-text", kind="textbook", document_key="doc-z")
    add_source(store, "a-comp", kind="companion", document_key="doc-c")
    store.upsert_batch("z-text", [item("t2", chapter_key="ch2", document_key="doc-z"), item("t1", chapter_key="ch1", document_key="doc-z")], [])
    store.upsert_batch("a-comp", [item("c1", chapter_key="ch1", document_key="doc-c")], [])

    result = _select(store, order="book_order")
    assert [v.number_label for v in result.items] == ["t1", "t2", "c1"]


def test_schema_is_ensured_again_after_the_file_is_deleted(tmp_path: Path) -> None:
    path = tmp_path / "qb" / "qb.sqlite3"
    QuestionBankStore(path)
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)
    store = QuestionBankStore(path)
    store.add_source("s", name="SYNTH s", kind="textbook")
