"""Shared helpers of the contract tests: load a schema file and validate one role of it."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
VENDOR_OCR = CONTRACTS / "vendor" / "gradus-ocr"


def example(schema: str, name: str) -> dict[str, Any]:
    return json.loads((CONTRACTS / "examples" / schema / name).read_text(encoding="utf-8"))


def load_schema(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def validator(path: Path, role: str) -> Draft202012Validator:
    """A validator for the definition that the schema file names under ``x-roles[role]``."""
    document = load_schema(path)
    root = {key: value for key, value in document.items() if key != "x-roles"}
    root["$ref"] = f"#/$defs/{document['x-roles'][role]}"
    Draft202012Validator.check_schema(root)
    return Draft202012Validator(root)


def errors(path: Path, role: str, instance: Any) -> list[str]:
    return [e.message for e in validator(path, role).iter_errors(instance)]


def sha256_listing(directory: Path) -> dict[str, str]:
    """``{file name: digest}`` as recorded in ``SHA256SUMS`` of a vendored directory."""
    listed: dict[str, str] = {}
    for line in (directory / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, name = line.split(None, 1)
        listed[name.strip()] = digest
    return listed
