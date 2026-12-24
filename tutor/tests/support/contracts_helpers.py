"""Helpers of the contract tests: load a schema file and validate one role of it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT.parent / "contracts"


def load_schema(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def errors(path: Path, role: str, instance: Any) -> list[str]:
    """Validation messages of ``instance`` against the definition ``x-roles[role]`` of a schema file."""
    document = load_schema(path)
    root = {key: value for key, value in document.items() if key != "x-roles"}
    root["$ref"] = f"#/$defs/{document['x-roles'][role]}"
    Draft202012Validator.check_schema(root)
    return [e.message for e in Draft202012Validator(root).iter_errors(instance)]
