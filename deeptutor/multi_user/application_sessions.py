"""Account-owned application sessions, addressed only by SHA-256 token digest."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import sqlite3
import time

from .paths import get_admin_path_service

# A successor whose cookie never reached the browser may be issued again after this.
RENEWAL_RETRY_SECONDS = 300


@dataclass(frozen=True)
class ApplicationSession:
    user_id: str
    created_at: int
    expires_at: int
    device_credential_id: str
    device_session_nonce_hash: str
    session_generation: int


class InactiveSourceSession(Exception):
    """The source session cannot authorize another session."""


class RecentlyRenewed(Exception):
    """Another request has just renewed this session."""


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def register_session(
    token: str,
    *,
    user_id: str,
    created_at: int,
    expires_at: int,
    device_credential_id: str = "",
    device_session_nonce_hash: str = "",
    session_generation: int = 0,
    source_session_digest: str | None = None,
    encrypted_id_token: bytes | None = None,
    renews_source: bool = False,
) -> None:
    """Commit state before returning a token to its caller; never store the token.

    With ``renews_source`` the session continues its source's login: it takes over
    the ID token needed for logout, and either one's logout ends both.
    """
    path = get_admin_path_service().get_application_sessions_db()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=1)) as conn, conn:
        path.chmod(0o600)
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS sessions (
                token_digest TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                revoked_at INTEGER,
                encrypted_id_token BLOB,
                device_credential_id TEXT NOT NULL DEFAULT '',
                device_session_nonce_hash TEXT NOT NULL DEFAULT '',
                session_generation INTEGER NOT NULL DEFAULT 0,
                login_digest TEXT NOT NULL DEFAULT '',
                renewed_at INTEGER NOT NULL DEFAULT 0
            )"""
        )
        columns = _session_columns(conn)
        for name, kind in (
            ("session_generation", "INTEGER NOT NULL DEFAULT 0"),
            ("login_digest", "TEXT NOT NULL DEFAULT ''"),
            ("renewed_at", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE sessions ADD COLUMN {name} {kind}")
        conn.execute("CREATE INDEX IF NOT EXISTS sessions_user_id ON sessions(user_id)")
        if source_session_digest is not None:
            source = _active_session(conn, source_session_digest)
            if (
                source is None
                or source.user_id != user_id
                or source.session_generation != session_generation
                or source.device_credential_id != device_credential_id
                or source.device_session_nonce_hash != device_session_nonce_hash
            ):
                raise InactiveSourceSession("Source session is no longer active")
        login_digest = ""
        if renews_source:
            if source_session_digest is None:
                raise ValueError("A renewal needs its source session")
            login_digest, renewed_at, encrypted_id_token = conn.execute(
                """SELECT COALESCE(NULLIF(login_digest, ''), token_digest), renewed_at,
                          encrypted_id_token
                   FROM sessions WHERE token_digest = ?""",
                (source_session_digest,),
            ).fetchone()
            if created_at - renewed_at < RENEWAL_RETRY_SECONDS:
                raise RecentlyRenewed("This session has just been renewed")
            conn.execute(
                "UPDATE sessions SET renewed_at = ? WHERE token_digest = ?",
                (created_at, source_session_digest),
            )
        conn.execute(
            """INSERT INTO sessions
               (token_digest, user_id, created_at, expires_at,
                device_credential_id, device_session_nonce_hash, session_generation,
                encrypted_id_token, login_digest)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                token_digest(token),
                user_id,
                created_at,
                expires_at,
                device_credential_id,
                device_session_nonce_hash,
                session_generation,
                encrypted_id_token,
                login_digest,
            ),
        )


def _session_columns(conn: sqlite3.Connection) -> set[str]:
    return {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}


def _active_session(conn: sqlite3.Connection, digest: str) -> ApplicationSession | None:
    # Existing rows predate the account generation and belong to generation zero.
    generation = "session_generation" if "session_generation" in _session_columns(conn) else "0"
    row = conn.execute(
        f"""SELECT user_id, created_at, expires_at,
                   device_credential_id, device_session_nonce_hash, {generation}
            FROM sessions
            WHERE token_digest = ? AND revoked_at IS NULL AND expires_at > ?""",
        (digest, int(time.time())),
    ).fetchone()
    return ApplicationSession(*row) if row else None


def active_session(digest: str) -> ApplicationSession | None:
    """Missing, unreadable, revoked or expired state denies authentication."""
    path = get_admin_path_service().get_application_sessions_db()
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as conn:
            return _active_session(conn, digest)
    except (OSError, sqlite3.Error):
        return None


def _revoke(column: str, value: str) -> int:
    path = get_admin_path_service().get_application_sessions_db()
    if not path.exists():
        return 0
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=1)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute(
            f"UPDATE sessions SET revoked_at = ? WHERE {column} = ? AND revoked_at IS NULL",
            (int(time.time()), value),
        )
        return cursor.rowcount


def forget_id_tokens(user_id: str) -> None:
    """Remove the login provider's tokens of every session of an account."""
    path = get_admin_path_service().get_application_sessions_db()
    if not path.exists():
        return
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=1)) as conn, conn:
        conn.execute("UPDATE sessions SET encrypted_id_token = NULL WHERE user_id = ?", (user_id,))


def _login_sessions(conn: sqlite3.Connection, digest: str) -> set[str]:
    """Every session of the login this one belongs to, renewed ones included."""
    if "login_digest" not in _session_columns(conn):
        return {digest}
    rows = conn.execute(
        """WITH login(digest) AS (
               SELECT COALESCE(NULLIF(login_digest, ''), token_digest)
               FROM sessions WHERE token_digest = ?
           )
           SELECT token_digest FROM sessions, login
           WHERE token_digest = login.digest OR login_digest = login.digest""",
        (digest,),
    )
    return {row[0] for row in rows} | {digest}


def login_started_at(digest: str) -> int | None:
    """When the login began that this session belongs to, however often it was renewed."""
    path = get_admin_path_service().get_application_sessions_db()
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1)) as conn:
        digests = _login_sessions(conn, digest)
        marks = ", ".join("?" * len(digests))
        return conn.execute(
            f"SELECT MIN(created_at) FROM sessions WHERE token_digest IN ({marks})",
            tuple(digests),
        ).fetchone()[0]


def _end_login(token: str) -> tuple[int, tuple[str, bytes] | None]:
    """Revoke a login and hand over its encrypted logout material; only one caller wins."""
    from deeptutor.access.streams import registry

    digest = token_digest(token)
    digests = {digest}
    path = get_admin_path_service().get_application_sessions_db()
    try:
        if not path.exists():
            return 0, None
        with (
            closing(sqlite3.connect(f"{path.as_uri()}?mode=rw", uri=True, timeout=1)) as conn,
            conn,
        ):
            conn.execute("BEGIN IMMEDIATE")
            digests = _login_sessions(conn, digest)
            marks = ", ".join("?" * len(digests))
            material = conn.execute(
                f"""SELECT user_id, encrypted_id_token FROM sessions
                    WHERE token_digest IN ({marks}) AND revoked_at IS NULL
                      AND encrypted_id_token IS NOT NULL LIMIT 1""",
                tuple(digests),
            ).fetchone()
            revoked = conn.execute(
                f"""UPDATE sessions SET revoked_at = ?
                    WHERE token_digest IN ({marks}) AND revoked_at IS NULL""",
                (int(time.time()), *digests),
            ).rowcount
            conn.execute(
                f"UPDATE sessions SET encrypted_id_token = NULL WHERE token_digest IN ({marks})",
                tuple(digests),
            )
        return revoked, material
    finally:
        for ended in digests:
            registry.revoke(digest=ended)


def revoke_session(token: str) -> int:
    return _end_login(token)[0]


def revoke_and_take_id_token(token: str) -> tuple[str, bytes] | None:
    return _end_login(token)[1]


def revoke_user_sessions(user_id: str, *, close_streams: bool = True) -> int:
    """Revoke all sessions, including already expired rows, without reviving any."""
    from deeptutor.access.streams import registry

    try:
        return _revoke("user_id", user_id)
    finally:
        if close_streams:
            registry.revoke(user_id=user_id)
