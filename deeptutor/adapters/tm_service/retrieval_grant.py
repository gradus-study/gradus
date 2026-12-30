"""Per-turn HMAC grants for tm-service retrieval requests."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import re
import time
from typing import Any

_TOKEN_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")


@dataclass(frozen=True, slots=True)
class RetrievalGrant:
    user_id: str
    session_id: str
    workspace: str
    kb_names: tuple[str, ...]
    turn_id: str
    exp: int


class GrantError(Exception):
    """A grant is invalid, expired, or broader than the request."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class RetrievalGrantSigner:
    """Issue compact HMAC-SHA256 retrieval grants."""

    def __init__(self, secret: str, clock=time.time) -> None:
        self._secret = secret.encode("utf-8")
        self._clock = clock

    def issue(
        self,
        user_id: str,
        workspace: str,
        kb_names: Sequence[str],
        turn_id: str,
        lifetime_seconds: float,
        *,
        session_id: str,
    ) -> str:
        payload = {
            "v": 2,
            "session_id": session_id,
            "user_id": user_id,
            "workspace": workspace,
            "kb_names": list(kb_names),
            "turn_id": turn_id,
            "exp": math.ceil(self._clock() + lifetime_seconds),
        }
        encoded_payload = self._encode_json(payload)
        signature = hmac.new(
            self._secret,
            encoded_payload,
            hashlib.sha256,
        ).digest()
        return f"{encoded_payload.decode('ascii')}.{self._b64url(signature)}"

    @staticmethod
    def _encode_json(payload: dict[str, Any]) -> bytes:
        raw = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return RetrievalGrantSigner._b64url_bytes(raw)

    @staticmethod
    def _b64url(raw: bytes) -> str:
        return RetrievalGrantSigner._b64url_bytes(raw).decode("ascii")

    @staticmethod
    def _b64url_bytes(raw: bytes) -> bytes:
        return base64.urlsafe_b64encode(raw).rstrip(b"=")


class RetrievalGrantVerifier:
    """Verify grant integrity, expiry, and request binding."""

    def __init__(self, secret: str, clock=time.time) -> None:
        self._secret = secret.encode("utf-8")
        self._clock = clock

    def verify(self, token: str) -> RetrievalGrant:
        try:
            payload_segment, signature_segment = token.split(".")
            self._require_segment(payload_segment)
            self._require_segment(signature_segment)
            supplied_signature = self._decode_segment(signature_segment)
            expected_signature = hmac.new(
                self._secret,
                payload_segment.encode("ascii"),
                hashlib.sha256,
            ).digest()
            if not hmac.compare_digest(supplied_signature, expected_signature):
                raise ValueError
            payload = json.loads(self._decode_segment(payload_segment).decode("utf-8"))
            grant = self._parse_payload(payload)
        except (
            AttributeError,
            binascii.Error,
            UnicodeError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
        ):
            raise GrantError("grant_invalid", "retrieval grant is invalid") from None

        if grant.exp <= int(self._clock()):
            raise GrantError("grant_expired", "retrieval grant has expired")
        return grant

    def authorize(
        self,
        grant: RetrievalGrant,
        *,
        user_id: str,
        workspace: str,
        turn_id: str,
        kb_names: Sequence[str],
    ) -> None:
        if user_id != grant.user_id or workspace != grant.workspace or turn_id != grant.turn_id:
            raise GrantError("grant_invalid", "retrieval grant does not match this request")
        if not set(kb_names).issubset(grant.kb_names):
            raise GrantError(
                "kb_forbidden", "retrieval grant does not cover the requested knowledge base"
            )

    def _parse_payload(self, payload: object) -> RetrievalGrant:
        if not isinstance(payload, dict) or type(payload.get("v")) is not int:
            raise ValueError
        if payload["v"] != 2:
            raise ValueError

        user_id = payload.get("user_id")
        session_id = payload.get("session_id")
        workspace = payload.get("workspace")
        kb_names = payload.get("kb_names")
        turn_id = payload.get("turn_id")
        exp = payload.get("exp")
        if not isinstance(user_id, str) or not isinstance(workspace, str):
            raise ValueError
        if not isinstance(session_id, str) or not session_id:
            raise ValueError
        if not isinstance(turn_id, str) or type(exp) is not int:
            raise ValueError
        if not isinstance(kb_names, list) or any(not isinstance(name, str) for name in kb_names):
            raise ValueError
        return RetrievalGrant(
            user_id=user_id,
            session_id=session_id,
            workspace=workspace,
            kb_names=tuple(kb_names),
            turn_id=turn_id,
            exp=exp,
        )

    @staticmethod
    def _require_segment(segment: str) -> None:
        if not segment or _TOKEN_SEGMENT.fullmatch(segment) is None:
            raise ValueError

    @staticmethod
    def _decode_segment(segment: str) -> bytes:
        padding = "=" * (-len(segment) % 4)
        return base64.urlsafe_b64decode(segment + padding)


__all__ = [
    "GrantError",
    "RetrievalGrant",
    "RetrievalGrantSigner",
    "RetrievalGrantVerifier",
]
