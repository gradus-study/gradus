"""Provider side of the tutor's contracts: drift, versioning, real samples."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
import sys
import unittest

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
for _path in (ROOT, ROOT / "plugin", ROOT / "tests" / "support", ROOT / "tests" / "integration"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import contracts_examples as examples  # noqa: E402
from contracts_helpers import CONTRACTS, errors, load_schema  # noqa: E402
import test_tm_service as svc  # noqa: E402  the service harness (real pipe, local stub backend)

from service.tm_service import contracts  # noqa: E402
from service.tm_service.app import create_app  # noqa: E402
from service.tm_service.bridge import DeepTutorBridgeClient  # noqa: E402
from service.tm_service.schemas import StreamEvent  # noqa: E402
from tm.host.ports import BridgeRetrievalPort  # noqa: E402

OWNED = sorted(contracts.build_schema_documents())
STREAM = CONTRACTS / "tm.stream_event.v11.json"
TURN = CONTRACTS / "tm.turn_request.v10.json"
LEARNING = CONTRACTS / "tm.learning_event.v6.json"
AUTH = {"Authorization": f"Bearer {svc.TOKEN}"}


def focus_payload(kp="kp-1", relation="teach", navigation="continue"):
    return {
        "points": []
        if relation == "off_syllabus"
        else [
            {
                "kp_id": kp,
                "relation": relation,
                "coverage": "partial",
                "learner_said": "Asked about the point.",
                "taught": "The defining property.",
            }
        ],
        "navigation": navigation,
    }


class SchemaFileTests(unittest.TestCase):
    def test_status_requires_a_known_stage_and_done_has_no_presentation_compatibility_field(
        self,
    ) -> None:
        status = {
            "type": "status",
            "data": {"description": "working", "done": False, "stage": "planning"},
        }
        self.assertEqual(errors(STREAM, "event", status), [])
        self.assertTrue(
            errors(
                STREAM,
                "event",
                {"type": "status", "data": {"description": "working", "done": False}},
            )
        )
        self.assertTrue(
            errors(STREAM, "event", {**status, "data": {**status["data"], "stage": "guessing"}})
        )
        done = {"type": "done", "data": {"session_id": "s", "turn_id": "t"}}
        self.assertEqual(errors(STREAM, "event", done), [])
        schema = contracts.build_schema_documents()["tm.stream_event.v11.json"]
        self.assertNotIn("presentation", schema["$defs"]["DoneData"]["properties"])
        self.assertIn("content event text follows tm.presentation.v2", schema["$comment"])

    def test_schema_files_equal_model_export(self) -> None:
        canon = contracts.canonical_schema
        for name, document in contracts.build_schema_documents().items():
            with self.subTest(name=name):
                actual = json.loads((CONTRACTS / name).read_text(encoding="utf-8"))
                self.assertEqual(
                    canon(actual),
                    canon(document),
                    f"contracts/{name} drifted from its model; run scripts/export_contracts.py",
                )
                self.assertEqual(
                    (CONTRACTS / name).read_text(encoding="utf-8"),
                    contracts.render_schema(document),
                )

    def test_canonical_compare_ignores_title_cosmetics_only(self) -> None:
        canon = contracts.canonical_schema
        base = {"a": {"title": "A", "type": "string"}, "properties": {"title": {"type": "string"}}}
        self.assertEqual(
            canon(base), canon({"a": {"type": "string"}, "properties": base["properties"]})
        )
        self.assertNotEqual(
            canon(base), canon({"a": {"type": "integer"}, "properties": base["properties"]})
        )
        self.assertNotEqual(canon(base), canon({"a": base["a"], "properties": {}}))

    def test_examples_are_current_and_valid_for_their_schema_role(self) -> None:
        built = examples.build_examples()
        current_families = {Path(name).stem for name in contracts.build_schema_documents()}
        on_disk = {
            name: path for name, path in examples.example_files(CONTRACTS).items()
            if name.partition("/")[0] in current_families
        }
        self.assertEqual(set(on_disk), set(built), "run scripts/export_contracts.py")
        for name, value in built.items():
            with self.subTest(name=name):
                self.assertEqual(
                    on_disk[name].read_text(encoding="utf-8"), examples.render_example(value)
                )
                schema_name, _, file_name = name.partition("/")
                role = file_name.split(".")[0]
                self.assertEqual(errors(CONTRACTS / f"{schema_name}.json", role, value), [])

    def test_schema_files_are_draft_2020_12_with_versioned_id(self) -> None:
        for name in OWNED:
            with self.subTest(name=name):
                document = load_schema(CONTRACTS / name)
                Draft202012Validator.check_schema(document)
                self.assertEqual(
                    document["$schema"], "https://json-schema.org/draft/2020-12/schema"
                )
                self.assertEqual(
                    document["$id"], f"urn:gradus:contract:{name.removesuffix('.json')}"
                )


class I3PortDriftTests(unittest.TestCase):
    def test_bridge_port_protocol_matches_the_client_signatures(self) -> None:
        """The Protocol has every keyword the client takes, ``include_images`` among them."""
        for method in ("search", "figures"):
            with self.subTest(method=method):
                port = inspect.signature(getattr(BridgeRetrievalPort, method)).parameters
                client = inspect.signature(getattr(DeepTutorBridgeClient, method)).parameters
                port_names = [n for n in port if n != "self"]
                client_names = [n for n in client if n != "self"]
                self.assertEqual(port_names, client_names)
                for name in port_names:
                    self.assertEqual(port[name].default, client[name].default, name)
        self.assertIn("include_images", inspect.signature(BridgeRetrievalPort.figures).parameters)


class StreamAndTurnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        svc.TmServiceTests.setUpClass()

    @classmethod
    def tearDownClass(cls) -> None:
        svc.TmServiceTests.tearDownClass()

    def setUp(self) -> None:
        self.h = svc.TmServiceTests("test_full_turn_streams_ordered_events_and_calls_real_pipe")
        self.h.setUp()

    def tearDown(self) -> None:
        self.h.tearDown()

    def _post(self, body: dict) -> object:
        app = create_app(self.h._config(), retrieval=self.h._retrieval())
        with TestClient(app) as client:
            return client.post("/v1/turns", json=body, headers=AUTH)

    def test_request_sample_matches_schema_and_needs_the_v2_version(self) -> None:
        body = self.h._request(deeptutor=self.h._bound_course_block())
        self.assertEqual(errors(TURN, "request", body), [])
        self.assertTrue(errors(TURN, "request", {**body, "schema_version": "tm.turn_request.v1"}))
        self.assertTrue(
            errors(TURN, "request", {k: v for k, v in body.items() if k != "schema_version"})
        )
        self.assertTrue(errors(TURN, "request", {k: v for k, v in body.items() if k != "messages"}))

    def test_real_stream_lines_match_the_event_envelope(self) -> None:
        body = self.h._request(deeptutor=self.h._bound_course_block())
        response = self._post(body)
        self.assertEqual(response.status_code, 200)
        events = self.h._parse_ndjson(response.text)
        types = {event["type"] for event in events}
        self.assertTrue({"status", "content", "done"} <= types, types)
        statuses = [event for event in events if event["type"] == "status"]
        self.assertTrue(statuses)
        valid_stages = {"progress_review", "planning", "retrieval", "writing", "review", "output"}
        self.assertTrue(
            all(event["data"].get("stage") in valid_stages for event in statuses), statuses
        )
        done = next(event for event in events if event["type"] == "done")
        self.assertNotIn("presentation", done["data"])
        for event in events:
            self.assertEqual(errors(STREAM, "event", event), [], event)

    def test_error_then_done_lines_match_the_event_envelope(self) -> None:
        body = self.h._request()
        body["metadata"]["tm_params"] = "not-a-mapping"
        events = self.h._parse_ndjson(self._post(body).text)
        self.assertEqual([e["type"] for e in events], ["error", "done"])
        for event in events:
            self.assertEqual(errors(STREAM, "event", event), [], event)

    def test_a_too_long_style_card_is_a_422_with_the_length_and_never_the_content(self) -> None:
        body = self.h._request()
        body["style_card"] = {"description": "秘" * 401, "example": ""}
        response = self._post(body)
        self.assertEqual(response.status_code, 422)
        detail = response.json()["detail"]
        self.assertEqual([d["loc"][-1] for d in detail], ["description"])
        self.assertEqual(detail[0]["length"], 401)
        self.assertNotIn("秘", response.text)

    def test_only_v5_is_accepted_and_v4_is_rejected(self) -> None:
        body = self.h._request()
        self.assertEqual(body["schema_version"], "tm.turn_request.v10")
        self.assertEqual(self._post(body).status_code, 200)
        self.assertEqual(
            self._post({k: v for k, v in body.items() if k != "schema_version"}).status_code, 422
        )
        self.assertEqual(
            self._post({**body, "schema_version": "tm.turn_request.v5"}).status_code, 422
        )
        self.assertEqual(
            self._post({k: v for k, v in body.items() if k != "attachments"}).status_code, 422
        )


class HandoffTests(unittest.TestCase):
    """The line that hands a turn to academic affairs, and what such a turn may not carry."""

    @staticmethod
    def example(name: str) -> object:
        return json.loads(
            (CONTRACTS / "examples/tm.stream_event.v11" / name).read_text(encoding="utf-8")
        )

    def test_the_line_carries_a_bounded_request_and_nothing_else(self) -> None:
        def line(**data):
            return {"type": "handoff", "data": data}

        for request in ("x", "学" * 800):
            self.assertEqual(errors(STREAM, "event", line(request=request)), [])
        cases = {
            "empty": line(request=""),
            "blank": line(request=" \n\u3000"),
            "too long": line(request="学" * 801),
            "not text": line(request=1),
            "missing": line(),
            "a kind of task": line(request="x", kind="outline"),
            "no data": {"type": "handoff"},
        }
        for label, event in cases.items():
            with self.subTest(label):
                self.assertTrue(errors(STREAM, "event", event))
                turn = [event, self.example("event.done.json")]
                self.assertTrue(errors(STREAM, "turn", turn))
                with self.assertRaises(ValueError):
                    contracts.TurnEvents.model_validate(turn)

    def test_a_handed_over_turn_holds_only_progress_the_handoff_and_done(self) -> None:
        status, handoff, done = self.example("turn.handoff.json")

        def at(stage):
            return {**status, "data": {**status["data"], "stage": stage}}

        allowed = [at("progress_review"), at("planning"), at("retrieval"), handoff, done]
        for turn in (allowed, [handoff, done]):
            self.assertEqual(errors(STREAM, "turn", turn), [])
            contracts.TurnEvents.model_validate(turn)
        cases = {
            "two handoffs": [handoff, handoff, done],
            "no done": [status, handoff],
            "two dones": [handoff, done, done],
            "done without a turn": [handoff, {"type": "done", "data": {"session_id": "s"}}],
            "done with a wrong id": [
                handoff,
                {"type": "done", "data": {"session_id": "s", "turn_id": 1}},
            ],
            **{
                f"with {kind}": [self.example(f"event.{kind}.json"), handoff, done]
                for kind in ("content", "sources", "learning_event", "error")
            },
            **{
                f"reports {stage}": [at(stage), handoff, done]
                for stage in ("writing", "review", "output")
            },
        }
        for label, turn in cases.items():
            with self.subTest(label):
                self.assertTrue(errors(STREAM, "turn", turn))
                with self.assertRaises(ValueError):
                    contracts.TurnEvents.model_validate(turn)

    def test_the_order_of_a_handed_over_turn_is_checked_by_the_model_only(self) -> None:
        status, handoff, done = self.example("turn.handoff.json")
        for turn in ([done, handoff], [handoff, status, done], [handoff, done, status]):
            with self.subTest([event["type"] for event in turn]):
                self.assertEqual(errors(STREAM, "turn", turn), [])  # JSON Schema cannot say "after"
                with self.assertRaises(ValueError):
                    contracts.TurnEvents.model_validate(turn)

    def test_a_turn_without_a_handoff_is_not_restricted_here(self) -> None:
        turn = [
            self.example(f"event.{kind}.json") for kind in ("status", "content", "sources", "done")
        ]
        self.assertEqual(errors(STREAM, "turn", turn), [])
        contracts.TurnEvents.model_validate(turn)
        self.assertTrue(errors(STREAM, "turn", [{"type": "content", "data": {}}]))


class LearningEventTests(unittest.TestCase):
    BASE = {
        "schema": "tm.learning_event.v6",
        "session_id": "s1",
        "turn_id": "t1",
        "course_id": "course-synthetic",
        "seq": 1,
        "event_type": "move_executed",
        "phase": "performance",
        "move": "explain_concept",
        "move_subtype": "",
        "move_vocab_version": "d44.v2",
        "kp_id": "kp-1",
        "payload": {
            "hint_level": 1,
            "failure_codes": ["sign_error"],
            "passed": False,
        },
        "created_at": 1_800_000_000.5,
    }
    #: The turn_focus facts of a delivered teach turn.
    FOCUS = {
        "schema": "tm.learning_event.v6",
        "session_id": "s1",
        "turn_id": "t1",
        "course_id": "course-synthetic",
        "seq": 2,
        "event_type": "turn_focus",
        "kp_id": "kp-1",
        "payload": focus_payload(),
    }

    def ok(self, **changes) -> list[str]:
        sample = {**self.BASE, **changes}
        return errors(LEARNING, "event", sample)

    def test_vocabulary_is_the_v2_definition(self) -> None:
        self.assertEqual(contracts.LEARNING_EVENT_SCHEMA, "tm.learning_event.v6")
        self.assertEqual(
            contracts.TM_EVENT_TYPES,
            (
                "move_executed",
                "validator_result",
                "hint_given",
                "notation_introduced",
                "turn_focus",
            ),
        )
        self.assertEqual(contracts.PHASES, ("forethought", "performance", "reflection", ""))
        self.assertEqual(contracts.TURN_FOCUS_RELATIONS, ("teach", "qa"))
        self.assertEqual(contracts.TURN_FOCUS_COVERAGES, ("partial", "complete"))
        self.assertEqual(
            contracts.TURN_FOCUS_NAVIGATIONS, ("continue", "next", "return", "new_topic", "none")
        )
        self.assertEqual(contracts.DT_SEQ_BASE, 1_000_000)
        self.assertEqual((contracts.MAX_EVENTS_PER_TURN, contracts.MAX_PAYLOAD_BYTES), (64, 8192))

    def test_valid_samples_pass_for_every_tm_event_type(self) -> None:
        self.assertEqual(self.ok(), [])
        for event_type in contracts.TM_EVENT_TYPES:
            if event_type == "turn_focus":
                continue  # needs its own kp_id/payload shape, covered below
            with self.subTest(event_type=event_type):
                self.assertEqual(self.ok(event_type=event_type, move="m"), [])
        minimal = {k: self.BASE[k] for k in ("schema", "session_id", "turn_id", "course_id", "seq")}
        self.assertEqual(errors(LEARNING, "event", {**minimal, "event_type": "hint_given"}), [])
        self.assertEqual(self.ok(schema="tm.learning_event.v6.2"), [])

    def test_turn_focus_closed_sets_and_cross_rules(self) -> None:
        for relation, navigation, kp in (
            ("teach", "continue", "kp-1"),
            ("teach", "next", "kp-2"),
            ("teach", "return", "kp-0"),
            ("teach", "new_topic", "kp-9"),
            ("qa", "continue", "kp-1"),
            ("qa", "return", "kp-0"),
            ("off_syllabus", "none", None),
        ):
            with self.subTest(relation=relation, navigation=navigation):
                sample = {
                    **self.FOCUS,
                    "kp_id": kp,
                    "payload": focus_payload(kp, relation, navigation),
                }
                self.assertEqual(errors(LEARNING, "event", sample), [])
                self.assertEqual(
                    contracts.LearningEvent.model_validate(sample).to_wire()["kp_id"], kp
                )
        bad = {
            "teach without a point": {**self.FOCUS, "kp_id": None},
            "qa without a point": {
                **self.FOCUS,
                "kp_id": None,
                "payload": focus_payload(relation="qa"),
            },
            "off_syllabus with a point": {
                **self.FOCUS,
                "payload": focus_payload(relation="off_syllabus", navigation="none"),
            },
            "off_syllabus moving": {
                **self.FOCUS,
                "kp_id": None,
                "payload": focus_payload(relation="off_syllabus"),
            },
            "qa not moving": {
                **self.FOCUS,
                "payload": focus_payload(relation="qa", navigation="none"),
            },
            "teach not moving": {**self.FOCUS, "payload": focus_payload(navigation="none")},
            "unknown relation": {**self.FOCUS, "payload": focus_payload(relation="review")},
            "unknown navigation": {**self.FOCUS, "payload": focus_payload(navigation="skip")},
            "kp outside the Ident pattern": {**self.FOCUS, "kp_id": "kp 1"},
            "missing payload": {k: v for k, v in self.FOCUS.items() if k != "payload"},
            "missing kp_id key": {k: v for k, v in self.FOCUS.items() if k != "kp_id"},
            "missing points": {**self.FOCUS, "payload": {"navigation": "continue"}},
            "missing navigation": {**self.FOCUS, "payload": {"points": []}},
        }
        for label, sample in bad.items():
            with self.subTest(label):
                self.assertTrue(errors(LEARNING, "event", sample), label)
                with self.assertRaises(Exception):
                    contracts.LearningEvent.model_validate(sample)

    def test_turn_focus_null_kp_survives_the_wire(self) -> None:
        off = {
            **self.FOCUS,
            "course_id": None,
            "kp_id": None,
            "payload": focus_payload(relation="off_syllabus", navigation="none"),
        }
        wire = contracts.LearningEvent.model_validate(off).to_wire()
        self.assertIn("kp_id", wire)
        self.assertIsNone(wire["kp_id"])
        self.assertEqual(errors(LEARNING, "event", wire), [])
        # Every other event type still omits a None kp_id (absent ≠ null on the receiver).
        other = contracts.LearningEvent.model_validate({**self.BASE, "kp_id": None}).to_wire()
        self.assertNotIn("kp_id", other)

    def test_stream_line_with_a_learning_event_matches_the_envelope(self) -> None:
        self.assertEqual(errors(STREAM, "event", {"type": "learning_event", "data": self.BASE}), [])
        self.assertTrue(
            errors(STREAM, "event", {"type": "learning_event", "data": {**self.BASE, "seq": -1}})
        )
        self.assertEqual(
            errors(STREAM, "event", {"type": "learning_event", "data": self.FOCUS}), []
        )

    def test_invalid_shapes_are_outside_the_schema(self) -> None:
        cases = {
            "retired schema": dict(schema="tm.learning_event.v1"),
            "dt-produced type": dict(event_type="attempt_graded"),
            "removed event type": dict(event_type="prediction_recorded", move="m"),
            "seq in the DT range": dict(seq=1_000_000),
            "negative seq": dict(seq=-1),
            "bad phase": dict(phase="later"),
            "move_executed without move": dict(move=""),
            "bad move": dict(move="-x"),
            "long move": dict(move="m" * 65),
            "text too long": dict(session_id="s" * 2001),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.assertTrue(self.ok(**change), label)

    def test_removed_envelope_fields_are_dropped_by_the_wire_builder(self) -> None:
        data = {
            k: v
            for k, v in self.BASE.items()
            if k not in ("schema", "session_id", "turn_id", "course_id", "seq")
        }
        wire = contracts.learning_event_wire(
            {
                **data,
                "payload": {"kind": "worked_example", "source": "jev"},
                "step_index": 2,
                "task_id": "task-1",
                "facet": "math_proof",
                "support_level": 1,
            },
            session_id="s1",
            turn_id="t1",
            course_id="course-synthetic",
            seq=1,
            created_at=1_800_000_000.5,
        )
        for key in ("step_index", "task_id", "facet", "support_level"):
            self.assertNotIn(key, wire)

    def test_payload_whitelist_and_answer_ban(self) -> None:
        for key in (
            "answer",
            "answers",
            "expected_answer",
            "explanation",
            "correct",
            "correct_label",
            "content",
            "reply",
        ):
            with self.subTest(key=key):
                self.assertTrue(self.ok(payload={key: "x"}))
        self.assertTrue(self.ok(payload={"hint_level": True}))
        self.assertTrue(self.ok(payload={"reason": "has space"}))
        self.assertTrue(self.ok(payload={"symbol": "x" * 201}))
        self.assertEqual(
            self.ok(payload={"unknown_key": 1}), []
        )  # dropped (and counted) by the receiver
        # relation/navigation are accepted only on turn_focus (the relay's per-type whitelist).
        with self.assertRaises(ValueError):
            contracts.learning_event_wire(
                {
                    "event_type": "move_executed",
                    "move": "explain_concept",
                    "payload": {"relation": "teach", "navigation": "continue"},
                },
                session_id="s1",
                turn_id="t1",
                course_id="course-synthetic",
                seq=1,
                created_at=1_800_000_000.5,
            )

    def test_to_wire_uses_the_alias_and_omits_none(self) -> None:
        event = contracts.LearningEvent.model_validate(
            {**self.BASE, "created_at": None, "payload": {"hint_level": 1, "reason": None}}
        )
        wire = event.to_wire()
        self.assertEqual(wire["schema"], "tm.learning_event.v6")
        self.assertNotIn("schema_", wire)
        for key in ("created_at",):
            self.assertNotIn(key, wire)
        self.assertEqual(wire["payload"], {"hint_level": 1})
        self.assertEqual(errors(LEARNING, "event", wire), [])
        # populate_by_name: the Python field name works too.
        by_name = contracts.LearningEvent.model_validate(
            {
                **{k: v for k, v in self.BASE.items() if k != "schema"},
                "schema_": "tm.learning_event.v6",
            }
        )
        self.assertEqual(by_name.to_wire()["schema"], "tm.learning_event.v6")

    def test_schema_documents_that_absent_and_null_differ(self) -> None:
        description = load_schema(LEARNING)["$defs"]["LearningEvent"]["description"]
        self.assertIn("Absent and ``null`` are not equivalent", description)

    def test_model_accepts_what_the_schema_accepts(self) -> None:
        event = contracts.LearningEvent.model_validate(self.BASE)
        self.assertEqual(event.event_type, "move_executed")
        with self.assertRaises(Exception):
            contracts.LearningEvent.model_validate({**self.BASE, "event_type": "attempt_graded"})


if __name__ == "__main__":
    unittest.main()
