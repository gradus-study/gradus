# Modified by the Gradus project, 2026.
"""Application sessions for Casdoor-authenticated accounts."""

from dataclasses import dataclass
import hashlib
import logging
import os
import secrets
import sqlite3
import time

from deeptutor.multi_user.models import Role
from deeptutor.services.config import load_auth_settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration — read once at import time from runtime JSON settings
# ---------------------------------------------------------------------------

_AUTH_SETTINGS = load_auth_settings()

AUTH_ENABLED: bool = True
TOKEN_EXPIRE_HOURS: int = int(_AUTH_SETTINGS["token_expire_hours"])

_ALGORITHM = "HS256"
SESSION_ISSUER = "gradus"
SESSION_AUDIENCE = "gradus-app"
_SESSION_CLAIMS = frozenset({"sub", "iss", "aud", "iat", "exp", "jti"})


# ---------------------------------------------------------------------------
# Token payload
# ---------------------------------------------------------------------------


@dataclass
class TokenPayload:
    """Current account projection after JWT and session validation."""

    username: str
    role: str
    user_id: str = ""
    device_credential_id: str = ""
    device_session_nonce: str = ""
    device_session_nonce_hash: str = ""


# ---------------------------------------------------------------------------
# Password hashing — uses bcrypt directly (passlib is unmaintained for bcrypt 4+)
# ---------------------------------------------------------------------------


def hash_password(plain: str) -> str:
    """Hash a plaintext password. Use this to generate password hashes."""
    import bcrypt

    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    import bcrypt

    try:
        return bcrypt.checkpw(plain.encode(), hashed.encode())
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Local account projection
# ---------------------------------------------------------------------------


def _load_users() -> dict[str, dict]:
    """Read the local account projection without bootstrap credentials."""
    from deeptutor.multi_user.identity import load_users

    return load_users()


def add_user(
    username: str,
    plain_password: str,
    role: Role = "user",
) -> str:
    """
    Create a user in data/user/auth_users.json and return the stored login name.

    Creating never overwrites: a taken name (any letter case, bootstrap admin
    included) raises ``UsernameConflict``. The stored identifier is lower-case.

    The role defaults to 'user'. Pass role='admin' to elevate. When the store
    is empty the first user is automatically promoted to 'admin' regardless of
    the role argument.

    Creates the file (and parent directories) if they don't exist.
    """
    from deeptutor.multi_user.identity import save_user

    record = save_user(
        username,
        hash_password(plain_password),
        role=role,
        create_only=True,
    )
    stored = username.strip().lower()
    logger.info(
        "User '%s' saved with role=%r",
        stored,
        record.get("role", "user"),
    )
    return stored


def list_users() -> list[dict]:
    """Return a list of user info dicts (username, role, created_at) — no hashes."""
    from deeptutor.multi_user.identity import list_user_info

    return list_user_info()


def delete_user(username: str) -> bool:
    """
    Remove a user from the store. Returns True if the user existed.

    """
    from deeptutor.multi_user.identity import delete_user as _delete_user

    if not _delete_user(username):
        return False
    logger.info("User '%s' deleted", username)
    return True


def set_role(username: str, role: str) -> bool:
    """
    Change the role for an existing user. Returns True on success.

    Valid roles are the entries of ``VALID_ROLES``.
    """
    from deeptutor.multi_user.models import VALID_ROLES

    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role: {role!r}. Must be one of {sorted(VALID_ROLES)}.")

    from deeptutor.multi_user.identity import set_role as _set_role

    if not _set_role(username, role):  # type: ignore[arg-type]
        return False
    logger.info(f"User '{username}' role updated to {role!r}")
    return True


def set_avatar(username: str, avatar: str) -> bool:
    """
    Update the avatar marker for an existing user. Returns True on success.

    The marker is either '' (deterministic fallback), 'icon:<name>:<color>',
    or 'img:<version>' (managed by the avatar upload endpoint).
    """
    from deeptutor.multi_user.identity import set_avatar as _set_avatar

    if not _set_avatar(username, avatar):
        return False
    logger.info("User '%s' avatar updated", username)
    return True


def get_user_info(username: str) -> dict | None:
    """Return the public info dict for a single user, or None if unknown."""
    for item in list_users():
        if item.get("username") == username:
            return item
    return None


def get_about_me(username: str) -> dict[str, str] | None:
    """Return the account's saved 关于我."""
    from deeptutor.multi_user.identity import get_about_me as _get_about_me

    return _get_about_me(username)


def set_about_me(username: str, about_me: dict[str, str]) -> dict[str, str] | None:
    """Replace the account's saved 关于我."""
    from deeptutor.multi_user.identity import set_about_me as _set_about_me

    return _set_about_me(username, about_me)


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------


def create_token(
    username: str,
    role: str = "user",
    user_id: str | None = None,
    device_credential_id: str = "",
    device_session_nonce: str = "",
) -> str:
    """Compatibility entry for local callers; account state supplies identity and role."""
    if not user_id:
        record = _load_users().get(username) or {}
        user_id = str(record.get("id") or "")
    return issue_session(
        user_id,
        device_credential_id=device_credential_id,
        device_session_nonce=device_session_nonce,
    )


#: Renewal cannot carry one login past this; then the person signs in again.
MAX_LOGIN_SECONDS = 180 * 86400


def session_ttl_seconds() -> int:
    configured = os.environ.get("GRADUS_SESSION_TTL_SECONDS", "").strip()
    value = int(configured) if configured else TOKEN_EXPIRE_HOURS * 3600
    if value <= 0:
        raise ValueError("Application session TTL must be positive")
    return min(value, MAX_LOGIN_SECONDS)


def session_seconds_left(token: str) -> int:
    """Lifetime of a token issued here, for its cookie."""
    from jose import jwt

    return int(jwt.get_unverified_claims(token)["exp"]) - int(time.time())


def _session_signing_key() -> str:
    key = os.environ.get("GRADUS_SESSION_SIGNING_KEY", "")
    if not key:
        raise RuntimeError("GRADUS_SESSION_SIGNING_KEY is required")
    return key


def issue_session(
    user_id: str,
    *,
    device_credential_id: str = "",
    device_session_nonce: str = "",
    device_session_nonce_hash: str = "",
    source_session_digest: str | None = None,
    encrypted_id_token: bytes | None = None,
    renews_source: bool = False,
    latest_expiry: int | None = None,
) -> str:
    """Issue a fixed-expiry identity JWT only after its server session is committed."""
    from jose import jwt

    from deeptutor.access.account import Unauthenticated, resolve_user
    from deeptutor.multi_user.application_sessions import (
        InactiveSourceSession,
        active_session,
        register_session,
        revoke_session,
    )
    from deeptutor.multi_user.device_credentials import validate_device_token
    from deeptutor.multi_user.identity import get_session_generation

    key = _session_signing_key()
    resolve_user(user_id)
    generation = get_session_generation(user_id)
    if source_session_digest is not None:
        source = active_session(source_session_digest)
        if source is None or source.user_id != user_id or source.session_generation != generation:
            raise InactiveSourceSession("Source session is no longer active")
        device_credential_id = source.device_credential_id
        device_session_nonce = ""
        device_session_nonce_hash = source.device_session_nonce_hash
    nonce_hash = (
        hashlib.sha256(device_session_nonce.encode()).hexdigest()
        if device_session_nonce
        else device_session_nonce_hash
    )
    if device_credential_id or nonce_hash:
        if not device_credential_id or not validate_device_token(
            user_id, device_credential_id, session_nonce_hash=nonce_hash
        ):
            raise Unauthenticated("Device session is no longer active")
    now = int(time.time())
    expires_at = now + session_ttl_seconds()
    if latest_expiry is not None:
        expires_at = min(expires_at, latest_expiry)
    claims = {
        "sub": user_id,
        "iss": SESSION_ISSUER,
        "aud": SESSION_AUDIENCE,
        "iat": now,
        "exp": expires_at,
        "jti": secrets.token_urlsafe(32),
    }
    token = jwt.encode(claims, key, algorithm=_ALGORITHM)
    register_session(
        token,
        user_id=user_id,
        created_at=now,
        expires_at=claims["exp"],
        device_credential_id=device_credential_id,
        device_session_nonce_hash=nonce_hash,
        session_generation=generation,
        source_session_digest=source_session_digest,
        encrypted_id_token=encrypted_id_token,
        renews_source=renews_source,
    )
    # A concurrent disable must not leave a usable token after its revoke pass.
    try:
        resolve_user(user_id)
        if get_session_generation(user_id) != generation:
            raise Unauthenticated("Account sessions were revoked during issuance")
    except Unauthenticated:
        revoke_session(token)
        raise
    return token


def renew_session(token: str) -> str | None:
    """A successor for a session past half its life, or None to keep using this one.

    The old token stays valid until its own expiry, so requests and streams that
    already carry it are not cut off.
    """
    from deeptutor.access.account import Unauthenticated
    from deeptutor.core.errors import AccessError
    from deeptutor.multi_user.application_sessions import (
        InactiveSourceSession,
        RecentlyRenewed,
        active_session,
        login_started_at,
        token_digest,
    )

    digest = token_digest(token)
    try:
        session = active_session(digest)
        now = int(time.time())
        if (
            session is None
            or 2 * (session.expires_at - now) >= session.expires_at - session.created_at
        ):
            return None
        started_at = login_started_at(digest)
        if started_at is None:
            return None
        latest_expiry = started_at + MAX_LOGIN_SECONDS
        if min(now + session_ttl_seconds(), latest_expiry) <= session.expires_at:
            return None
        return issue_session(
            session.user_id,
            source_session_digest=digest,
            renews_source=True,
            latest_expiry=latest_expiry,
        )
    except (InactiveSourceSession, RecentlyRenewed, Unauthenticated):
        return None
    except (AccessError, sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        # The request itself was authorized; it is answered and a later one tries again.
        logger.warning("Could not renew an application session: %s", type(exc).__name__)
        return None


def decode_token(token: str) -> TokenPayload | None:
    """Validate identity JWT, active session state, then the current enabled account."""
    from jose import JWTError, jwt

    from deeptutor.access.account import Unauthenticated, resolve_user
    from deeptutor.multi_user.application_sessions import active_session, token_digest
    from deeptutor.multi_user.identity import get_session_generation

    if not token:
        return None
    try:
        payload = jwt.decode(
            token,
            _session_signing_key(),
            algorithms=[_ALGORITHM],
            issuer=SESSION_ISSUER,
            audience=SESSION_AUDIENCE,
        )
        if set(payload) != _SESSION_CLAIMS:
            return None
        if any(not isinstance(payload[k], str) or not payload[k] for k in ("sub", "jti")):
            return None
        if any(type(payload[k]) is not int for k in ("iat", "exp")):
            return None
        now = int(time.time())
        if payload["iat"] > now or payload["exp"] <= now or payload["exp"] <= payload["iat"]:
            return None
        user_id = payload["sub"]
        session = active_session(token_digest(token))
        if (
            session is None
            or session.user_id != user_id
            or session.created_at != payload["iat"]
            or session.expires_at != payload["exp"]
        ):
            return None
        user = resolve_user(user_id)
        if session.session_generation != get_session_generation(user_id):
            return None
        if session.device_credential_id:
            from deeptutor.multi_user.device_credentials import validate_device_token

            if not validate_device_token(
                user_id,
                session.device_credential_id,
                session_nonce_hash=session.device_session_nonce_hash,
            ):
                return None
        return TokenPayload(
            username=user.username,
            role=user.role,
            user_id=user_id,
            device_credential_id=session.device_credential_id,
            device_session_nonce_hash=session.device_session_nonce_hash,
        )
    except (JWTError, Unauthenticated, RuntimeError, OSError, ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Main auth entry point
# ---------------------------------------------------------------------------
