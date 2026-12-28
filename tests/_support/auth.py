# MIT-licensed project file (not derived from DeepTutor sources).
"""Signed synthetic application sessions for authenticated tests."""

import os
import secrets
import time

from jose import jwt

from deeptutor.multi_user.application_sessions import register_session
from deeptutor.multi_user.identity import get_session_generation
from deeptutor.services.auth import SESSION_AUDIENCE, SESSION_ISSUER, session_ttl_seconds


def signed_session_token(user_id: str) -> str:
    """Sign and register a token that the application auth verifier accepts."""
    now = int(time.time())
    claims = {
        "sub": user_id,
        "iss": SESSION_ISSUER,
        "aud": SESSION_AUDIENCE,
        "iat": now,
        "exp": now + session_ttl_seconds(),
        "jti": secrets.token_urlsafe(32),
    }
    token = jwt.encode(
        claims,
        os.environ["GRADUS_SESSION_SIGNING_KEY"],
        algorithm="HS256",
    )
    register_session(
        token,
        user_id=user_id,
        created_at=now,
        expires_at=claims["exp"],
        session_generation=get_session_generation(user_id),
    )
    return token
