"""Validation of the evidence-owned search contract at the consumer boundary."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from ..host.ports import BridgeError, BridgeFatalError

SEARCH_SCHEMA_VERSION = "dt.retrieval_search.v5"


@lru_cache
def _validator(role: str) -> Draft202012Validator:
    path = Path(__file__).resolve().parents[4] / "contracts/dt.retrieval_search.v5.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    return Draft202012Validator({
        "$ref": f"#/$defs/{schema['x-roles'][role]}", "$defs": schema["$defs"],
    })


def validate_search(payload: Mapping[str, Any], role: str) -> None:
    """Reject incompatible versions before checking the shape; never expose payload text."""
    version = payload.get("schema_version")
    if isinstance(version, str) and version != SEARCH_SCHEMA_VERSION:
        raise BridgeFatalError("unsupported_schema_version", "The retrieval contract version is not supported by this service")
    if not _validator(role).is_valid(payload):
        raise BridgeError("bridge_protocol", "Invalid retrieval search payload")
    if role == "response":
        for row in payload["sources"]:
            score = row.get("score")
            if score is not None and (
                isinstance(score, bool) or not isinstance(score, (int, float))
                or not math.isfinite(score) or not 0 <= score <= 1
            ):
                raise BridgeError("bridge_protocol", "Invalid retrieval search score")
