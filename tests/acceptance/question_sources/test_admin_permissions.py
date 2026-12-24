"""Every question-bank admin route is administrator-only; a learner is refused and the bank stays unchanged."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from tests.acceptance.question_bank.harness import SRC_A, expected_item_id

ITEM = expected_item_id(SRC_A, "1.1")

CALLS = [
    ("GET", "/api/question-bank/sources", None),
    ("POST", "/api/question-bank/sources", {"name": "SYNTH x", "kind": "textbook"}),
    ("PUT", f"/api/question-bank/sources/{SRC_A}", {"name": "SYNTH renamed"}),
    ("POST", f"/api/question-bank/sources/{SRC_A}/enabled", {"enabled": False}),
    ("GET", f"/api/question-bank/sources/{SRC_A}/stats", None),
    ("GET", f"/api/question-bank/sources/{SRC_A}/items", None),
    ("GET", f"/api/question-bank/items/{ITEM}", None),
]


def test_a_learner_gets_403_on_every_route_and_nothing_changes(admin_api) -> None:
    client = admin_api("user", seeded=True)
    before = client.store.list_sources()
    for method, path, body in CALLS:
        response = client.request(method, path, json=body)
        assert response.status_code == 403, (method, path)
        assert "SYNTH" not in response.text, (method, path)
    assert client.store.list_sources() == before


def test_an_administrator_is_let_through_every_route(admin_api) -> None:
    client = admin_api("admin", seeded=True)
    for method, path, body in CALLS:
        assert client.request(method, path, json=body).status_code < 400, (method, path)


def test_every_route_of_the_router_sits_behind_the_admin_gate() -> None:
    from deeptutor.api.routers import question_bank
    from deeptutor.api.routers.auth import require_admin

    gated = {d.dependency for d in question_bank.router.dependencies}
    assert require_admin in gated
    assert len(question_bank.router.routes) >= len(CALLS)


def test_the_manifest_declares_admin_auth_for_the_router() -> None:
    import json
    from pathlib import Path

    manifest = json.loads(
        (Path(__file__).resolve().parents[3] / "deeptutor" / "modules" / "manifests" / "mastery.json").read_text("utf-8")
    )
    entries = [r for r in manifest["routes"] if r["reference"].endswith("question_bank:router")]
    assert [e["auth"] for e in entries] == ["admin"]
