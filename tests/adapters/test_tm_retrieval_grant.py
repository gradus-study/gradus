"""HMAC retrieval grant and adapter issuance tests."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
from pathlib import Path

import pytest

from deeptutor.access.account import reset_current_user, set_current_user
from deeptutor.adapters.tm_service import capability
from deeptutor.adapters.tm_service.capability import build_turn_request
from deeptutor.adapters.tm_service.retrieval_grant import (
    GrantError,
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.core.context import TurnRuntimeContext, UnifiedContext
from deeptutor.multi_user.models import CurrentUser, UserScope
from deeptutor.services.workspace import context as workspace_context

SYNTHETIC_RETRIEVAL_SECRET = "synthetic-retrieval-secret-0123456789"
SYNTHETIC_RETRIEVAL_TOKEN = "synthetic-retrieval-bearer-0123456789"
SYNTHETIC_SERVICE_TOKEN = "synthetic-service-token-0123456789"
NOW = 2_000_000_000


def _user() -> CurrentUser:
    from tests.account_fixtures import persist_account

    return persist_account(
        CurrentUser(
            id="u_retrieval",
            username="retrieval-user",
            role="student",
            scope=UserScope(
                kind="user",
                user_id="u_retrieval",
                root=Path("/tmp/deeptutor-retrieval-grant"),
            ),
        )
    )


def _context() -> UnifiedContext:
    return UnifiedContext(
        session_id="session-grant",
        user_message="Explain the mean value theorem",
        conversation_history=[],
        active_capability="tm_mastery",
        knowledge_bases=["calculus"],
        language="en",
        runtime=TurnRuntimeContext(turn_id="turn-grant"),
    )


def _learning_context(knowledge_bases: list[str]) -> UnifiedContext:
    context = _context()
    context.metadata["mastery_mode"] = True
    context.knowledge_bases = knowledge_bases
    return context


def _signed(payload: dict[str, object], secret: str) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    segment = base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()
    signature = hmac.new(secret.encode(), segment.encode(), hashlib.sha256).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return f"{segment}.{encoded_signature}"


def _payload() -> dict[str, object]:
    return {
        "v": 2,
        "session_id": "session-grant",
        "user_id": "u_retrieval",
        "workspace": "ws_a",
        "kb_names": ["calculus"],
        "turn_id": "turn-grant",
        "exp": NOW + 60,
    }


def test_unconfigured_adapter_payload_has_no_retrieval_fields(monkeypatch) -> None:
    monkeypatch.delenv("TM_RETRIEVAL_SECRET", raising=False)
    monkeypatch.delenv("TM_RETRIEVAL_TOKEN", raising=False)
    token = set_current_user(_user())
    try:
        payload = build_turn_request(_context(), [])
    finally:
        reset_current_user(token)

    expected = {
        "schema_version": "tm.turn_request.v10",
        "handoff_allowed": False,
        "session_id": "session-grant",
        "turn_id": "turn-grant",
        "user": {"id": "u_retrieval", "role": "student"},
        "messages": [{"role": "user", "content": "Explain the mean value theorem"}],
        "style_card": {"description": "", "example": ""},
        "attachments": [],
        "earlier_turns": [],
        "metadata": {
            "tm_params": {},
            "deeptutor": {
                "capability": "tm_mastery",
                "workspace_mode": "",
                "mastery_path_id": "",
                "mastery_session_mode": "",
                "mastery_card_grade": {},
                "mastery_card_skip": {},
                "mastery_card_answered": False,
                "language": "en",
                "turn_id": "turn-grant",
                "course": {
                    "schema": "deeptutor.course.v1",
                    "status": "none",
                    "course_id": "",
                    "canonical_name": "",
                    "discipline": "",
                    "discipline_sub": "",
                    "aliases": [],
                    "path_id": "",
                    "path_status": "",
                    "kind": "",
                    "books": [],
                    "binding_id": "",
                    "binding_source": "",
                    "confirmed": False,
                },
                "course_id": "",
                "workspace_id": "",
                "superseded_turn_id": "",
                # The in-stream learning_event declaration.
                "learning_ingest": {"schema": "tm.learning_event.v4"},
                "citation_sources": True,
            },
        },
        "knowledge_bases": ["calculus"],
    }
    assert json.dumps(payload, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False)


def test_configured_adapter_issues_a_verifiable_turn_grant(monkeypatch) -> None:
    monkeypatch.setenv("TM_RETRIEVAL_SECRET", SYNTHETIC_RETRIEVAL_SECRET)
    monkeypatch.setenv("TM_RETRIEVAL_TOKEN", SYNTHETIC_RETRIEVAL_TOKEN)
    monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_SERVICE_TOKEN)
    monkeypatch.setenv("TM_SERVICE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")
    monkeypatch.setattr(workspace_context, "current_workspace_id", lambda: "ws_a")
    token = set_current_user(_user())

    def fixed_clock():
        return NOW

    issuer_type = capability.TurnGrantIssuer
    monkeypatch.setattr(
        capability,
        "TurnGrantIssuer",
        lambda settings, service: issuer_type(settings, service, clock=fixed_clock),
    )
    try:
        payload = build_turn_request(_context(), [])
    finally:
        reset_current_user(token)

    grant = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET).verify(payload["retrieval_grant"])
    assert payload["workspace"] == "ws_a"
    assert grant.user_id == "u_retrieval"
    assert grant.session_id == "session-grant"
    assert grant.workspace == "ws_a"
    assert grant.kb_names == ("calculus",)
    assert grant.turn_id == "turn-grant"
    assert grant.exp == NOW + 70


def test_learning_turn_ignores_client_knowledge_bases_for_body_and_grant(monkeypatch) -> None:
    monkeypatch.setenv("TM_RETRIEVAL_SECRET", SYNTHETIC_RETRIEVAL_SECRET)
    monkeypatch.setenv("TM_RETRIEVAL_TOKEN", SYNTHETIC_RETRIEVAL_TOKEN)
    monkeypatch.setenv("TM_SERVICE_TOKEN", SYNTHETIC_SERVICE_TOKEN)
    monkeypatch.setenv("TM_SERVICE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("TM_SERVICE_TURN_TIMEOUT_SECONDS", "10")
    monkeypatch.setattr(workspace_context, "current_workspace_id", lambda: "ws_a")
    token = set_current_user(_user())
    try:
        with_books = build_turn_request(
            _learning_context(
                ["book-1", "book-2", "book-3", "book-4", "book-5", "book-6", "book-7"],
            ),
            [],
        )
        without_books = build_turn_request(_learning_context([]), [])
    finally:
        reset_current_user(token)

    assert with_books["knowledge_bases"] == []
    assert without_books["knowledge_bases"] == []
    with_grant = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET).verify(
        with_books["retrieval_grant"]
    )
    without_grant = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET).verify(
        without_books["retrieval_grant"]
    )
    assert with_grant.kb_names == without_grant.kb_names == ()


def test_valid_hmac_grant_round_trips() -> None:
    signer = RetrievalGrantSigner(SYNTHETIC_RETRIEVAL_SECRET, clock=lambda: NOW)
    token = signer.issue(
        "u_retrieval", "ws_a", ["calculus"], "turn-grant", 125, session_id="session-grant"
    )
    grant = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET, clock=lambda: NOW + 10).verify(token)
    assert grant.exp == NOW + 125
    assert grant.session_id == "session-grant"


def test_fractional_clock_grant_lifetime_is_not_truncated() -> None:
    signer = RetrievalGrantSigner(
        SYNTHETIC_RETRIEVAL_SECRET,
        clock=lambda: 100.9,
    )
    token = signer.issue(
        "u_retrieval", "ws_a", ["calculus"], "turn-grant", 10, session_id="session-grant"
    )
    grant = RetrievalGrantVerifier(
        SYNTHETIC_RETRIEVAL_SECRET,
        clock=lambda: 110.5,
    ).verify(token)

    assert grant.exp == 111


@pytest.mark.parametrize("session_id", [None, "", 42])
def test_missing_or_invalid_conversation_is_not_a_valid_grant(session_id) -> None:
    payload = {**_payload(), "session_id": session_id}
    if session_id is None:
        del payload["session_id"]
    token = _signed(payload, SYNTHETIC_RETRIEVAL_SECRET)
    with pytest.raises(GrantError) as error:
        RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET, clock=lambda: NOW).verify(token)
    assert error.value.code == "grant_invalid"


@pytest.mark.parametrize("variant", ["payload", "signature", "wrong_secret", "segments"])
def test_tampered_or_wrong_secret_grant_is_invalid(variant: str) -> None:
    token = _signed(_payload(), SYNTHETIC_RETRIEVAL_SECRET)
    if variant == "payload":
        payload_segment, signature = token.split(".")
        replacement = "A" if payload_segment[0] != "A" else "B"
        token = f"{replacement}{payload_segment[1:]}.{signature}"
    elif variant == "signature":
        payload_segment, signature = token.split(".")
        replacement = "A" if signature[0] != "A" else "B"
        token = f"{payload_segment}.{replacement}{signature[1:]}"
    elif variant == "wrong_secret":
        token = _signed(_payload(), "another-synthetic-secret-0123456789")
    else:
        token = token.split(".", 1)[0]

    with pytest.raises(GrantError) as exc_info:
        RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET, clock=lambda: NOW).verify(token)
    assert exc_info.value.code == "grant_invalid"


def test_version_one_and_expired_grants_are_rejected() -> None:
    payload = {**_payload(), "v": 1}
    version_one = _signed(payload, SYNTHETIC_RETRIEVAL_SECRET)
    verifier = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET, clock=lambda: NOW)
    with pytest.raises(GrantError) as version_error:
        verifier.verify(version_one)
    assert version_error.value.code == "grant_invalid"

    expired = _signed({**_payload(), "exp": NOW}, SYNTHETIC_RETRIEVAL_SECRET)
    with pytest.raises(GrantError) as expired_error:
        verifier.verify(expired)
    assert expired_error.value.code == "grant_expired"


@pytest.mark.parametrize(
    ("user_id", "workspace", "turn_id", "kb_names", "code"),
    [
        ("u_other", "ws_a", "turn-grant", ["calculus"], "grant_invalid"),
        ("u_retrieval", "ws_b", "turn-grant", ["calculus"], "grant_invalid"),
        ("u_retrieval", "ws_a", "turn-other", ["calculus"], "grant_invalid"),
        ("u_retrieval", "ws_a", "turn-grant", ["other"], "kb_forbidden"),
    ],
)
def test_authorize_binds_identity_turn_and_kb_subset(
    user_id: str,
    workspace: str,
    turn_id: str,
    kb_names: list[str],
    code: str,
) -> None:
    verifier = RetrievalGrantVerifier(SYNTHETIC_RETRIEVAL_SECRET, clock=lambda: NOW)
    grant = verifier.verify(_signed(_payload(), SYNTHETIC_RETRIEVAL_SECRET))
    with pytest.raises(GrantError) as exc_info:
        verifier.authorize(
            grant,
            user_id=user_id,
            workspace=workspace,
            turn_id=turn_id,
            kb_names=kb_names,
        )
    assert exc_info.value.code == code
