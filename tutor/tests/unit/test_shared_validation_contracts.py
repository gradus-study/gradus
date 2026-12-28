"""Keep the tutor's shared validators aligned with the service edge."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SERVICES = ROOT / "tutor" / "plugin" / "tm" / "services"


def test_shared_service_modules_do_not_import_http_edge_or_private_siblings():
    for name in ("turn_boundary", "turn_model", "academic_contracts", "snapshot_validation"):
        path = SERVICES / f"{name}.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("service"), path
                assert not any(alias.name.startswith("_") for alias in node.names), path
            elif isinstance(node, ast.Import):
                assert not any(alias.name.startswith("service") for alias in node.names), path


def test_shared_academic_contracts_match_edge_exports_and_schema_files():
    from service.tm_service import contracts, learning, snapshot
    from tm.services import academic_contracts, snapshot_validation

    assert contracts.PIPE_KEYS == academic_contracts.PIPE_KEYS == learning.PIPE_KEYS
    assert contracts.PAYLOAD_KEYS_BY_TYPE == academic_contracts.PAYLOAD_KEYS_BY_TYPE == learning.PAYLOAD_KEYS_BY_TYPE
    assert contracts.PracticeRequestData.model_json_schema() == academic_contracts.PracticeRequestData.model_json_schema()
    assert snapshot.SNAPSHOT_SCHEMA == snapshot_validation.SNAPSHOT_SCHEMA
    for name, document in contracts.build_schema_documents().items():
        path = ROOT / "contracts" / name
        assert contracts.render_schema(document) == path.read_text(encoding="utf-8")
