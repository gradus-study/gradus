# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
from pathlib import Path

from deeptutor.api.contracts.export import render_contracts, write_contracts

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _enum_values(schema: dict, name: str) -> set[str]:
    definition = schema["$defs"][name]
    return set(definition["enum"])


def test_frontend_contract_export_is_deterministic(tmp_path) -> None:
    first = render_contracts()
    second = render_contracts()

    assert first == second
    write_contracts(tmp_path)
    written = {
        path.name: path.read_text(encoding="utf-8") for path in sorted(tmp_path.glob("*.json"))
    }
    assert written == first
    for content in written.values():
        assert content.endswith("\n")
        canonical = json.loads(json.dumps(json.loads(content), sort_keys=True))
        if "x-my-ai-stack-modified" in canonical:
            canonical = {
                "x-my-ai-stack-modified": canonical.pop("x-my-ai-stack-modified"),
                **canonical,
            }
        assert json.dumps(canonical, ensure_ascii=False, indent=2) + "\n" == content


def test_turn_schema_contains_the_complete_v4_lifecycle() -> None:
    protocol = json.loads(render_contracts()["turn-protocol.json"])

    assert _enum_values(protocol, "TurnStatus") == {
        "queued",
        "running",
        "waiting_input",
        "completed",
        "failed",
        "cancelled",
    }
    assert "wait_for_input" in _enum_values(protocol, "StreamEventType")
    assert "worker_lost" in _enum_values(protocol, "TurnFailureCode")
    assert protocol["properties"]["protocol_version"]["default"] == "8.0"
    assert protocol["properties"]["minimum_web_protocol_version"]["default"] == "8.0"
    openapi = json.loads(render_contracts()["openapi.json"])
    assert openapi["x-deeptutor-web-protocol-version"] == "8.0"
    for schema in (
        protocol["$defs"]["StartTurnCommand"],
        openapi["components"]["schemas"]["TurnRequest"],
    ):
        assert schema["additionalProperties"] is False
        assert (
            not {
                "consult_partner_id",
                "partner_discussion_group_id",
                "partner_group_references",
                "_".join(("reply", "language", "override")),
            }
            & schema["properties"].keys()
        )
        assert schema["properties"]["answer_by"]["anyOf"][0]["pattern"] == r"^subagent:\S.*$"
    assert "/api/sessions/{session_id}/reply-language" not in openapi["paths"]


def test_turn_schema_publishes_the_sources_event_row_shape() -> None:
    protocol = json.loads(render_contracts()["turn-protocol.json"])

    row = protocol["$defs"]["SourceRow"]
    number = [item for item in row["properties"]["n"]["anyOf"] if item["type"] == "integer"]
    assert number == [{"minimum": 1, "type": "integer"}]
    assert protocol["$defs"]["SourcesEventMetadata"]["properties"]["sources"]["items"] == {
        "$ref": "#/$defs/SourceRow"
    }
    assert {"source_row", "sources_event_metadata"} <= set(protocol["properties"])


def test_openapi_operation_ids_are_unique_for_type_generation() -> None:
    openapi = json.loads(render_contracts()["openapi.json"])
    operation_ids = [
        operation["operationId"]
        for path_item in openapi["paths"].values()
        for operation in path_item.values()
        if isinstance(operation, dict) and "operationId" in operation
    ]

    assert len(operation_ids) == len(set(operation_ids))


def test_committed_openapi_matches_the_rendered_contract(monkeypatch) -> None:
    """A backend route or model change must ship with the regenerated artifact."""
    from deeptutor.api.main import app

    # Other API tests may inspect the singleton app and populate FastAPI's
    # OpenAPI cache before this contract is rendered.  This test owns the
    # rendered state, so always build it from the current route table.
    monkeypatch.setattr(app, "openapi_schema", None)
    committed = (PROJECT_ROOT / "web" / "contracts" / "schema" / "openapi.json").read_text(
        encoding="utf-8"
    )

    assert committed == render_contracts()["openapi.json"]


def test_committed_trace_preview_contract_matches_the_rendered_contract() -> None:
    """The web preview reads its row cap, byte budgets and field whitelist here."""
    committed = (PROJECT_ROOT / "web" / "contracts" / "schema" / "trace-preview.json").read_text(
        encoding="utf-8"
    )

    assert committed == render_contracts()["trace-preview.json"]


def test_book_catalogue_route_and_models_are_exported() -> None:
    openapi = json.loads(render_contracts()["openapi.json"])

    operation = openapi["paths"]["/api/kb-catalog/books"]["get"]
    assert operation["operationId"]
    success = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert success["$ref"].endswith("/CatalogResponse")
    response = openapi["components"]["schemas"]["CatalogResponse"]
    assert response["additionalProperties"] is False
    assert set(response["required"]) == {
        "total",
        "offset",
        "limit",
        "items",
        "libraries",
        "disciplines",
    }
    book = openapi["components"]["schemas"]["CatalogBookModel"]
    assert book["additionalProperties"] is False
    for hidden in ("upload_refs", "sources", "tags", "source_kind", "base_dir"):
        assert hidden not in book["properties"]
    alone = openapi["paths"]["/api/kb-catalog/book"]["get"]
    success = alone["responses"]["200"]["content"]["application/json"]["schema"]
    assert success["$ref"].endswith("/BookPresenceModel")
    presence = openapi["components"]["schemas"]["BookPresenceModel"]
    assert set(presence["required"]) == {"book_id", "present", "book", "position"}
    assert {"$ref": "#/components/schemas/CatalogBookModel"} in (
        presence["properties"]["book"]["anyOf"]
    )


def test_exported_runtime_contract_contains_no_secret_defaults() -> None:
    rendered = render_contracts()
    combined = "\n".join(rendered.values()).lower()

    assert "redis://" not in combined
    protocol = json.loads(rendered["turn-protocol.json"])
    runtime = protocol["$defs"]["RuntimeStatus"]
    assert "redis_url" not in runtime["properties"]
    assert "password" not in runtime["properties"]
    assert "token" not in runtime["properties"]


def test_check_mode_reports_drift_without_writing(tmp_path) -> None:
    write_contracts(tmp_path)
    target = tmp_path / "turn-protocol.json"
    target.write_text("{}\n", encoding="utf-8")

    changed = write_contracts(tmp_path, check=True)

    assert changed == ["turn-protocol.json"]
    assert target.read_text(encoding="utf-8") == "{}\n"
