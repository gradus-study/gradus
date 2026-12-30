"""Endpoint-independent synthetic examples for the unserved session-source draft."""

from __future__ import annotations

import json
from typing import Any

from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.adapters.tm_service.session_source_v2_contract import (
    SESSION_SOURCE_V2_SCHEMA_VERSION,
    SessionSourceV2Request,
    SessionSourceV2Response,
)

NOT_FOUND = {"error": {"code": "session_source_not_found", "message": "Session source not found"}}


def build_session_source_v2_examples() -> dict[str, Any]:
    grant = RetrievalGrantSigner("SYNTH-session-source-secret", clock=lambda: 2_000_000_000).issue(
        "SYNTH-student", "", [], "SYNTH-requesting-turn", 300, session_id="s"
    )
    common = {
        "schema_version": SESSION_SOURCE_V2_SCHEMA_VERSION,
        "grant": grant,
        "user_id": "SYNTH-student",
        "turn_id": "SYNTH-requesting-turn",
    }
    out: dict[str, Any] = {}
    for case, message_id, text in (
        ("current_session", "42", "SYNTH: original exchange in this session."),
        ("cross_session", "84", "SYNTH: original exchange in another owned session."),
    ):
        request = {**common}
        if case == "current_session":
            request["archive_id"] = f"hs-tutor-{message_id}"
        else:
            request["source"] = {
                "session_id": "SYNTH-earlier-session",
                "turn_id": "SYNTH-earlier-turn",
            }
        content = json.dumps(
            {
                "archive_id": f"hs-tutor-{message_id}",
                "messages": [
                    {"role": "user", "content": "SYNTH: what did we discuss?"},
                    {"role": "assistant", "content": text},
                ],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        response = {
            "schema_version": SESSION_SOURCE_V2_SCHEMA_VERSION,
            "archive_id": f"hs-tutor-{message_id}",
            "content": content,
            "offset": 0,
            "next_offset": None,
            "total_chars": len(content),
        }
        out[f"dt.session_source.v2/request.{case}.json"] = SessionSourceV2Request.model_validate(
            request
        ).model_dump(exclude_none=True)
        out[f"dt.session_source.v2/response.{case}.json"] = SessionSourceV2Response.model_validate(
            response
        ).model_dump()
    out["dt.session_source.v2/request.not_found.json"] = {
        **common,
        "source": {"session_id": "SYNTH-unavailable-session", "turn_id": "SYNTH-unavailable-turn"},
    }
    out["dt.error.v1/envelope.404_session_source_not_found.json"] = NOT_FOUND
    return out
