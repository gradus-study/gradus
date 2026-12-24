"""Encrypted OIDC transactions in the account session database, consumed atomically."""

import base64
from contextlib import closing
import hashlib
import json
import os
import secrets
import sqlite3
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .paths import get_admin_path_service


class OIDCRejected(ValueError):
    """A safe category for invalid configuration or untrusted OIDC input."""


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _cipher() -> AESGCM:
    try:
        raw = os.environ.get("GRADUS_OIDC_STATE_KEY", "")
        key = base64.b64decode(raw, altchars=b"-_", validate=True)
        if len(key) != 32:
            raise ValueError
        return AESGCM(key)
    except (ValueError, TypeError):
        raise OIDCRejected("OIDC state key must be base64-encoded 32 bytes") from None


def encrypt(value: str, purpose: str) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + _cipher().encrypt(nonce, value.encode(), purpose.encode())


def decrypt(value: bytes, purpose: str) -> str:
    from cryptography.exceptions import InvalidTag

    try:
        return _cipher().decrypt(value[:12], value[12:], purpose.encode()).decode()
    except (InvalidTag, ValueError, UnicodeError, TypeError):
        raise OIDCRejected("Invalid encrypted OIDC state") from None


def create(purpose: str, binding: str, payload: dict, ttl: int = 600) -> str:
    handle = secrets.token_urlsafe(32)
    encrypted = encrypt(json.dumps(payload), purpose + ":" + digest(handle))
    path = get_admin_path_service().get_application_sessions_db()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=1)) as conn, conn:
        path.chmod(0o600)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS oidc_transactions (
                digest TEXT PRIMARY KEY, purpose TEXT NOT NULL, binding TEXT NOT NULL,
                expires_at INTEGER NOT NULL, payload BLOB NOT NULL)"""
        )
        now = int(time.time())
        conn.execute("DELETE FROM oidc_transactions WHERE expires_at <= ?", (now,))
        conn.execute(
            "INSERT INTO oidc_transactions VALUES (?, ?, ?, ?, ?)",
            (digest(handle), purpose, digest(binding), now + min(ttl, 600), encrypted),
        )
    return handle


def consume(purpose: str, handle: str, binding: str) -> dict:
    if not handle or not binding or len(handle) > 128 or len(binding) > 128:
        raise OIDCRejected("Invalid or expired OIDC transaction")
    path = get_admin_path_service().get_application_sessions_db()
    try:
        with (
            closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=1)) as conn,
            conn,
        ):
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """SELECT payload FROM oidc_transactions
                   WHERE digest = ? AND purpose = ? AND binding = ? AND expires_at > ?""",
                (digest(handle), purpose, digest(binding), int(time.time())),
            ).fetchone()
            if row is None:
                raise OIDCRejected("Invalid or expired OIDC transaction")
            conn.execute("DELETE FROM oidc_transactions WHERE digest = ?", (digest(handle),))
    except sqlite3.Error:
        raise OIDCRejected("Invalid or expired OIDC transaction") from None
    return json.loads(decrypt(row[0], purpose + ":" + digest(handle)))
