"""Units for the planner structured fields: the snapshot check
and the style card fields. Fakes only, no network."""

from __future__ import annotations

from pathlib import Path
import sys

from pydantic import ValidationError
import pytest

_ROOT = Path(__file__).resolve().parents[2]
for _p in (str(_ROOT), str(_ROOT / "plugin")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import snapshot_v4 as V4

from service.tm_service.schemas import StyleCard  # noqa: E402
from service.tm_service.snapshot import SnapshotChecker  # noqa: E402
from tm.services.contract import ContractBuilder  # noqa: E402


class Snap:
    """Builders for v4 snapshots (a class, not module-level functions)."""

    @staticmethod
    def meta(snapshot=None):
        return V4.metadata(
            V4.snapshot(V4.current("a", "二次函数")) if snapshot is None else snapshot
        )


class TestSnapshotChecker:
    """The edge validates deeptutor.mastery_snapshot.v4 only; any other version is an invalid snapshot."""

    def test_the_contract_examples_have_no_errors(self):
        for name in ("first_point", "mid_course", "off_cursor", "unavailable"):
            assert SnapshotChecker.errors(V4.metadata(V4.example(name))) == [], name

    def test_view_rules_the_schema_cannot_express(self):
        current = V4.current("a", "甲")
        cases = {
            "duplicate_id": V4.snapshot(
                current, [V4.prerequisite("b", "乙"), V4.prerequisite("b", "乙")]
            ),
            "contains_current": V4.snapshot(current, [V4.prerequisite("a", "甲")]),
            "is_current": V4.snapshot(current, [], V4.previous("a", "甲")),
        }
        for code, snapshot in cases.items():
            assert any(code in e for e in SnapshotChecker.errors(V4.metadata(snapshot))), code

    def test_bounds_from_the_schema(self):
        too_many_turns = V4.snapshot(
            V4.current("a", "甲", recent_turns=[V4.turn(i) for i in range(6)])
        )
        too_many_prereqs = V4.snapshot(
            V4.current("a", "甲"), [V4.prerequisite(f"p{i}", "x") for i in range(9)]
        )
        bad_status = V4.snapshot(V4.current("a", "甲", status="unknown"))
        bad_relation = V4.snapshot(
            V4.current("a", "甲", recent_turns=[{**V4.turn(), "relation": "chat"}])
        )
        for snapshot in (too_many_turns, too_many_prereqs, bad_status, bad_relation):
            assert SnapshotChecker.errors(V4.metadata(snapshot))

    def test_other_versions_and_v2_fields_are_refused_and_no_snapshot_is_fine(self):
        for schema in ("deeptutor.mastery_snapshot.v1", "deeptutor.mastery_snapshot.v2"):
            meta = Snap.meta()
            meta["deeptutor"]["mastery_snapshot"]["schema"] = schema
            assert SnapshotChecker.errors(meta), schema
        for key, value in (
            ("knowledge_points", []),
            ("tier", "high"),
            ("theta", 1400.0),
            ("truncated", False),
        ):
            meta = Snap.meta()
            meta["deeptutor"]["mastery_snapshot"][key] = value
            assert SnapshotChecker.errors(meta), key
        meta = Snap.meta()
        meta["deeptutor"]["mastery_snapshot"]["current"]["threshold"] = 0.9
        assert SnapshotChecker.errors(meta)
        assert SnapshotChecker.errors({}) == []
        assert SnapshotChecker.errors({"deeptutor": {"mastery_snapshot": None}}) == []

    def test_a_ready_snapshot_needs_the_view_keys(self):
        for key in ("current", "prerequisites", "previous"):
            meta = Snap.meta()
            del meta["deeptutor"]["mastery_snapshot"][key]
            assert any("ready_without_view" in e for e in SnapshotChecker.errors(meta)), key

    def test_the_published_schema_agrees(self):
        import json

        from jsonschema import Draft202012Validator

        path = _ROOT.parent / "contracts" / "deeptutor.mastery_snapshot.v4.json"
        doc = json.loads(path.read_text(encoding="utf-8"))
        root = {k: v for k, v in doc.items() if k != "x-roles"}
        root["$ref"] = "#/$defs/MasterySnapshotV4"
        validator = Draft202012Validator(root)
        good = Snap.meta()["deeptutor"]["mastery_snapshot"]
        assert not list(validator.iter_errors(good)) and SnapshotChecker.errors(Snap.meta()) == []
        bad = {k: v for k, v in good.items() if k != "previous"}
        assert list(validator.iter_errors(bad)) and SnapshotChecker.errors(V4.metadata(bad))

    def test_unavailable_snapshot_needs_no_view(self):
        assert SnapshotChecker.errors(V4.metadata(V4.unavailable())) == []


class TestRequestFields:
    CARD = {"description": "", "example": ""}

    def test_padded_text_is_rejected_not_stripped(self):
        for field in ("description", "example"):
            for padded in (" x", "x ", "x\n", "\nx"):
                with pytest.raises(ValidationError, match=field):
                    StyleCard.model_validate({**self.CARD, field: padded})
        assert (
            StyleCard.model_validate({**self.CARD, "description": "第一行\n第二行"}).description
            == "第一行\n第二行"
        )

    def test_address_rejects_every_line_separator(self):
        for sep in ("\n", "\r", "\x0b", "\x0c", "\x85", "\u2028", "\u2029"):
            with pytest.raises(ValidationError, match="address"):
                StyleCard.model_validate({**self.CARD, "address": "a" + sep + "b"})

    def test_exported_schema_agrees_on_padding_and_separators(self):
        import json

        from jsonschema import Draft202012Validator

        doc = json.loads(
            (_ROOT.parent / "contracts" / "tm.turn_request.v10.json").read_text(encoding="utf-8")
        )
        root = {k: v for k, v in doc.items() if k != "x-roles"}
        root["$ref"] = "#/$defs/StyleCard"
        validator = Draft202012Validator(root)
        for field, bad in (
            ("address", "a\u2028b"),
            ("address", "a\x0bb"),
            ("address", " a"),
            ("description", "a "),
            ("example", " a"),
        ):
            assert list(validator.iter_errors({**self.CARD, field: bad})), (field, bad)
        assert not list(validator.iter_errors({**self.CARD, "description": "a\nb"}))

    def test_removed_preference_definitions_are_absent(self):
        from service.tm_service.contracts import build_schema_documents

        defs = build_schema_documents()["tm.turn_request.v10.json"]["$defs"]
        assert "ExplanationPrefs" not in defs and "ExplanationItems" not in defs
        assert "required" not in defs["TurnMetadata"]


class TestNodeMode:
    """Snapshot v4 carries no outline node mode: node_mode is never set from the snapshot."""

    @staticmethod
    def contract(**over):
        return {
            "course": "课程",
            "topic": "二次函数",
            "discipline": "engineering",
            "source": "s",
            "forbidden_scope": "无",
            "check_required": True,
            "mode": "standard",
            "step_anchor": "",
            **over,
        }

    def test_no_node_mode_comes_from_the_snapshot(self):
        contract = self.contract()
        assert (
            ContractBuilder.attach_node_mode(contract, Snap.meta(), focus_point={"id": "a"}) is None
        )
        assert "node_mode" not in contract
        assert ContractBuilder.attach_node_mode(self.contract(), {}) == "no_ready_snapshot"
