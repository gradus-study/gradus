"""Shared builders for the question-bank gates. Synthetic data only: every source name and stem carries SYNTH.

Implementation modules are imported lazily (``qbank_module``), so a missing module fails the test that needs it
rather than the whole collection. Item ids in expectations are computed here from the frozen formula, not by
calling the implementation.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from contextlib import closing
import hashlib
import importlib
from pathlib import Path
import sqlite3
from typing import Any

SRC_A = "src-a"  # textbook, kb-a, doc-a
SRC_B = "src-b"  # companion, kb-b, doc-b
SRC_C = "src-c"  # workbook, no kb, doc-c
SRC_D = "src-d"  # textbook, kb-a, doc-a, DISABLED

SEED_ONE = "seed-one"
SEED_TWO = "seed-two"

CHOICE_OPTIONS = [
    {"label": "A", "body": "SYNTH option A"},
    {"label": "B", "body": "SYNTH option B"},
]

ALL_QTYPES = ("choice", "fill", "calculation", "short", "essay", "proof", "synthesis", "design")


def qbank_module(name: str) -> Any:
    return importlib.import_module(f"deeptutor.learning.qbank.{name}")


def qb_db_path(root: Path) -> Path:
    return root / "question_bank" / "qb.sqlite3"


def new_store(root: Path) -> Any:
    return qbank_module("store").QuestionBankStore(qb_db_path(root))


def expected_item_id(source_id: str, number_label: str, variant: str = "") -> str:
    """The frozen formula, written out independently of the implementation."""
    return hashlib.sha256(f"{source_id}|{number_label}|{variant}".encode()).hexdigest()[:32]


def connect(path: Path) -> Any:
    return closing(sqlite3.connect(str(path)))


def add_source(
    store: Any,
    source_id: str,
    *,
    kind: str,
    kb_name: str | None = None,
    document_key: str | None = None,
    enabled: bool = True,
    license: str = "CC BY 4.0",
) -> None:
    store.add_source(
        source_id,
        name=f"SYNTH {source_id}",
        kind=kind,
        kb_name=kb_name,
        document_key=document_key,
        license_name=license,
        enabled=enabled,
    )


def item(number: str, **overrides: Any) -> dict[str, Any]:
    """One synthetic item row for ``upsert_batch``; ``overrides`` change only what a test needs."""
    row: dict[str, Any] = {
        "number_label": number,
        "chapter_key": "ch01",
        "chapter_label": "SYNTH chapter 1",
        "section": "",
        "ordinal": 1,
        "stem": f"SYNTH stem {number}",
        "qtype": "choice",
        "is_proof": False,
        "verifiability": "V1",
        "difficulty": None,
        "answer_status": "official",
        "kind": "exercise",
        "status": "active",
        "document_key": "doc-a",
        "source_digest": "digest-1",
        "block_ids": [],
        "page": 1,
        "kp_labels": ["kp-1"],
        "options": [],
        "practice_level": "verify",
        "practice_kind": "standard",
    }
    row.update(overrides)
    return row


def solution(number: str, *, origin: str = "official", verification: str = "verified", final: str = "SYNTH-FINAL", variant: str = "") -> dict[str, Any]:
    """One synthetic solution row for ``upsert_batch``."""
    row: dict[str, Any] = {
        "number_label": number,
        "origin": origin,
        "text": f"SYNTH worked solution for {number}",
        "final_answer": final,
        "accepted_answers": [final],
        "verification_status": verification,
        "method": "SYNTH-method",
        "report": "",
    }
    if variant:
        row["variant"] = variant
    return row


# --- the bank used by select, ordering, visibility, and isolation gates ---------------------------------------

A_ITEMS = [
    item("1.1", ordinal=1, qtype="choice", difficulty="easy", kp_labels=["kp-1"], options=CHOICE_OPTIONS),
    item("1.2", ordinal=2, qtype="short", difficulty=None, kp_labels=["kp-1"]),
    item("1.3", ordinal=3, qtype="proof", is_proof=True, verifiability="V3", difficulty="hard", kp_labels=["kp-3"]),
    item("2.1", chapter_key="ch02", chapter_label="SYNTH chapter 2", ordinal=1, qtype="calculation", difficulty=None, kp_labels=["kp-2"]),
    item("2.2", chapter_key="ch02", chapter_label="SYNTH chapter 2", ordinal=2, qtype="essay", verifiability="V2", difficulty="medium", kp_labels=["kp-2"]),
    item("3.1", chapter_key="ch03", chapter_label="SYNTH chapter 3", ordinal=1, qtype="choice", status="draft"),
    item("3.2", chapter_key="ch03", chapter_label="SYNTH chapter 3", ordinal=2, qtype="choice", status="stale"),
    item("3.3", chapter_key="ch03", chapter_label="SYNTH chapter 3", ordinal=3, qtype="fill", kind="example"),
    item("3.4", chapter_key="ch03", chapter_label="SYNTH chapter 3", ordinal=4, qtype="design", verifiability="V3", kp_labels=["kp-3"]),
]
A_SOLUTIONS = [
    solution("1.1"),
    solution("1.2", origin="ai_generated"),
    solution("2.1", origin="ai_generated", verification="failed"),
    solution("2.2"),
    solution("3.1"),
    solution("3.2"),
    solution("3.3"),
    solution("3.4"),
]

#: (source, number) pairs that a default select must return: active, enabled, exercise, visible.
DEFAULT_VISIBLE = {
    (SRC_A, "1.1"),
    (SRC_A, "1.2"),
    (SRC_A, "1.3"),
    (SRC_A, "2.1"),
    (SRC_A, "2.2"),
    (SRC_A, "3.4"),
    (SRC_B, "1.1"),
    (SRC_C, "1.1"),
}

#: The subset that a gradable-only select must return (V1 with official or verified solution).
GRADABLE = {(SRC_A, "1.1"), (SRC_A, "1.2"), (SRC_B, "1.1"), (SRC_C, "1.1")}

#: Source kind for each (source, number) that a default select may return.
KIND_OF_SOURCE = {SRC_A: "textbook", SRC_B: "companion", SRC_C: "workbook"}


def ids(pairs: set[tuple[str, str]] | list[tuple[str, str]]) -> set[str]:
    return {expected_item_id(source, number) for source, number in pairs}


def seed_bank(store: Any) -> None:
    add_source(store, SRC_A, kind="textbook", kb_name="kb-a", document_key="doc-a", enabled=True)
    store.upsert_batch(SRC_A, A_ITEMS, A_SOLUTIONS)
    add_source(store, SRC_B, kind="companion", kb_name="kb-b", document_key="doc-b", enabled=True)
    store.upsert_batch(
        SRC_B,
        [item("1.1", document_key="doc-b", kp_labels=["kp-1"], options=CHOICE_OPTIONS)],
        [solution("1.1")],
    )
    add_source(store, SRC_C, kind="workbook", document_key=None, enabled=True, license="CC BY 4.0")
    store.upsert_batch(
        SRC_C,
        [item("1.1", document_key="doc-c", qtype="short", difficulty="easy", kp_labels=["kp-2"])],
        [solution("1.1", origin="ai_generated")],
    )
    add_source(store, SRC_D, kind="textbook", kb_name="kb-a", document_key="doc-a", enabled=False)
    store.upsert_batch(SRC_D, [item("1.1", document_key="doc-a", options=CHOICE_OPTIONS)], [solution("1.1")])


def seeded_store(root: Path) -> Any:
    store = new_store(root)
    seed_bank(store)
    return store


def bank_items() -> list[dict[str, Any]]:
    """Every synthetic item row this harness writes (used by the fixture-stem gate)."""
    rows = list(A_ITEMS)
    rows.append(item("1.1", document_key="doc-b"))
    rows.append(item("1.1", document_key="doc-c", qtype="short"))
    rows.append(item("1.1", document_key="doc-a"))
    return rows


def bank_source_names() -> list[str]:
    return [f"SYNTH {SRC_A}", f"SYNTH {SRC_B}", f"SYNTH {SRC_C}", f"SYNTH {SRC_D}"]


def select(store: Any, **kwargs: Any) -> Any:
    """Run one select through the service; limit defaults to 50 and order to priority_random."""
    service = qbank_module("service")
    kwargs.setdefault("limit", 50)
    kwargs.setdefault("order", "priority_random")
    kwargs.setdefault("seed", SEED_ONE)
    return service.QuestionBankService(store).select(service.SelectQuery(**kwargs))

