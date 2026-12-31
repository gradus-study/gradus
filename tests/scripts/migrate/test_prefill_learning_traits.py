"""Synthetic coverage for the private learning-trait prefill importer."""

import json
from types import SimpleNamespace

import pytest

from deeptutor.learning.db import LearningDatabase
from deeptutor.learning.trait_store import TraitStore
from deeptutor.services.session.events import SessionScope
from scripts.migrate import prefill_learning_traits
from scripts.migrate.prefill_learning_traits import import_entries


def _entry(*, statement="Synthetic counting cases are a useful starting point"):
    return {
        "user_id": "synthetic-student",
        "requires_external_consent": False,
        "consent": False,
        "trait": {
            "kind": "worked_cases",
            "statement": statement,
            "situation": "When comparing two synthetic counting expressions",
            "failure_boundary": "Not established outside counting examples",
            "approach": "Start with two small synthetic collections",
            "tutor_use": "Offer a small counting example before abstraction",
            "alternatives": ["The prompt may have supplied the comparison"],
            "next_check": "Check whether the student initiates a comparison again",
            "counterexample_searched": True,
            "evidence": [
                {
                    "role": "support_worked",
                    "source": "prefill",
                    "session_id": "synthetic-prefill-source",
                    "turn_ids": ["synthetic-turn-1"],
                    "hint_level": "none",
                    "paths_offered": 2,
                    "same_problem": False,
                    "occurred_at": 100.0,
                    "learner_quote": "I checked both counts.",
                    "quote_turn_id": "synthetic-turn-1",
                    "note": "The synthetic student independently checked both counts.",
                }
            ],
        },
    }


def _store(tmp_path):
    return TraitStore(
        LearningDatabase(tmp_path / "learning"),
        scope=SessionScope("synthetic-student", ""),
    )


def test_repeated_apply_does_not_create_duplicate_traits(tmp_path):
    store = _store(tmp_path)
    stores = {"synthetic-student": store}

    first = import_entries([_entry()], stores, apply=True)
    second = import_entries([_entry()], stores, apply=True)

    assert first["imported"] == 1
    assert second["already_present"] == 1
    assert len(store.list_traits()) == 1


def test_dry_run_only_counts_without_writing(tmp_path):
    store = _store(tmp_path)

    result = import_entries([_entry()], {"synthetic-student": store}, apply=False)

    assert result["would_import"] == 1
    assert store.list_traits() == []


def test_cli_dry_run_validates_private_input_without_opening_any_database(
    tmp_path, monkeypatch, capsys
):
    input_path = tmp_path / "private-input.json"
    input_path.write_text(
        json.dumps({"entries": [_entry()]}),
        encoding="utf-8",
    )

    def fail_if_opened(_root_map):
        raise AssertionError("dry-run must not open a learning database")

    monkeypatch.setattr(prefill_learning_traits, "_stores", fail_if_opened)

    assert prefill_learning_traits.main(["--input", str(input_path)]) == 0
    output = capsys.readouterr().out
    assert '"would_import": 1' in output
    assert "synthetic-student" not in output
    assert str(input_path) not in output


def test_apply_requires_owner_confirmation_before_opening_database(tmp_path, monkeypatch, capsys):
    input_path = tmp_path / "private-input.json"
    input_path.write_text(json.dumps({"entries": [_entry()]}), encoding="utf-8")

    def fail_if_opened(_root_map):
        raise AssertionError("apply without owner confirmation must not open a database")

    monkeypatch.setattr(prefill_learning_traits, "_stores", fail_if_opened)

    assert (
        prefill_learning_traits.main(
            ["--input", str(input_path), "--root-map", str(tmp_path / "roots.json"), "--apply"]
        )
        == 1
    )
    assert "input_or_store_unavailable" in capsys.readouterr().err


def test_root_map_must_match_the_exact_account_scope(tmp_path, monkeypatch):
    from deeptutor.multi_user import paths as account_paths

    users_root = tmp_path / "users"
    account_root = users_root / "synthetic-student"
    account_root.mkdir(parents=True)
    wrong_root = tmp_path / "wrong-account"
    wrong_root.mkdir()
    monkeypatch.setattr(account_paths, "USERS_ROOT", users_root)
    monkeypatch.setattr(
        account_paths,
        "scope_for_user",
        lambda user_id, *, is_admin: SimpleNamespace(root=users_root / user_id),
    )

    prefill_learning_traits._validate_root_map(
        {"synthetic-student": account_root},
        [_entry()],
    )
    with pytest.raises(ValueError, match="root_map_scope_mismatch"):
        prefill_learning_traits._validate_root_map(
            {"synthetic-student": wrong_root},
            [_entry()],
        )


def test_student_deleted_prefill_is_not_restored(tmp_path):
    store = _store(tmp_path)
    stores = {"synthetic-student": store}
    assert import_entries([_entry()], stores, apply=True)["imported"] == 1
    trait_id = store.list_traits()[0]["id"]
    assert store.delete_by_student(trait_id, now=101.0)

    result = import_entries([_entry()], stores, apply=True)

    assert result["rejected_by_store"] == 1
    assert store.list_traits() == []
    assert store.list_removals()[0]["reason"] == "student_deleted"


def test_malformed_entry_is_rejected_as_a_whole_and_consent_is_explicit(tmp_path):
    store = _store(tmp_path)
    malformed = _entry()
    malformed["trait"]["evidence"][0]["unexpected"] = "not accepted"
    no_consent = _entry()
    no_consent["requires_external_consent"] = True
    no_consent["consent"] = False
    consented_external = _entry(statement="Consented synthetic export")
    consented_external["requires_external_consent"] = True
    consented_external["consent"] = True

    result = import_entries(
        [
            malformed,
            no_consent,
            _entry(statement="Valid synthetic entry"),
            consented_external,
        ],
        {"synthetic-student": store},
        apply=True,
    )

    assert result["malformed"] == 1
    assert result["consent_missing"] == 1
    assert result["imported"] == 2
    assert len(store.list_traits()) == 2
    assert {item["statement"] for item in store.list_traits()} == {
        "Valid synthetic entry",
        "Consented synthetic export",
    }
