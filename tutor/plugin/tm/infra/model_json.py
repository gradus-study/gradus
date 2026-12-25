"""Reads the JSON object a model wrote, also when its LaTeX has single backslashes."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

_FENCE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```\s*$", re.S)
_MISREAD = re.compile(r"[\t\n\r\x08\x0c](?=[A-Za-z])|[\x08\x0c]")
_KEPT_ESCAPE = re.compile(r'\\(?:\\|"|/|u[0-9A-Fa-f]{4}|[bfnrt](?![A-Za-z]))|\\')


def parse_json_object(text: str) -> Optional[Dict[str, Any]]:
    """Tolerate fenced JSON and model-written single-backslash LaTeX, not old plan fields."""
    body = (text or "").strip()
    fenced = _FENCE.match(body)
    if fenced:
        body = fenced.group(1).strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    body = body[start:end + 1]
    parsed = _loads(body)
    if parsed is None or _has_misread(parsed):
        repaired = _loads(_KEPT_ESCAPE.sub(_double_lone, body))
        if repaired is not None:
            parsed = repaired
    return parsed


def _has_misread(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_MISREAD.search(value))
    if isinstance(value, dict):
        return any(_has_misread(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_misread(item) for item in value)
    return False


def _double_lone(match: "re.Match[str]") -> str:
    return "\\\\" if match.group(0) == "\\" else match.group(0)


def _loads(body: str) -> Optional[Dict[str, Any]]:
    try:
        value = json.loads(body)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None
