# Modified by the Gradus project, 2026.
"""Auth router — login, logout, status, registration, profile, and user-management endpoints."""

import asyncio
import base64
from contextvars import Token as _CtxToken
import csv
from dataclasses import replace
import io
import ipaddress
import logging
import os
import re
import secrets
import sqlite3
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import (
    APIRouter,
    Cookie,
    Depends,
    File,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
    status,
)
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, ValidationError, field_validator

from deeptutor.services.config import load_auth_settings
from deeptutor.services.config.origins import browser_origin_allowed

_SECURE = bool(load_auth_settings()["cookie_secure"])

from deeptutor.access import Unauthenticated
from deeptutor.access.account import user_from_token_payload
from deeptutor.access.casdoor_client import Denied
from deeptutor.multi_user import oidc, oidc_state
from deeptutor.multi_user.about_me import AboutMe
from deeptutor.multi_user.application_sessions import (
    revoke_and_take_id_token,
    revoke_session,
)
from deeptutor.multi_user.audit import log_admin_action, log_usage
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.multi_user.device_credentials import (
    heartbeat_device_credential,
    list_device_credentials,
    revoke_device_credential,
)
from deeptutor.multi_user.display_name import (
    AdminCreateDisplayName,
    DisplayNameField,
    DisplayNameRecordMissing,
    InvalidDisplayName,
)
from deeptutor.multi_user.identity import (
    UsernameConflict,
    UserStoreUnavailable,
    get_user_by_id,
)
from deeptutor.multi_user.session_handoff import (
    HandoffError,
    canonical_host,
    is_loopback_host,
)
from deeptutor.services.auth import (
    TokenPayload,
    add_user,
    decode_token,
    delete_user,
    get_about_me,
    get_user_info,
    issue_session,
    list_users,
    session_ttl_seconds,
    set_about_me,
    set_avatar,
    set_role,
)
from deeptutor.services.codex_auth.contracts import CodexAuthError
from deeptutor.services.codex_auth.service import deliver_codex_oauth_callback

logger = logging.getLogger(__name__)

router = APIRouter()

_COOKIE_NAME = "dt_token"
AUTH_COOKIE_NAME = _COOKIE_NAME
_USER_IMPORT_MAX_BYTES = 2 * 1024 * 1024
_USER_IMPORT_MAX_ROWS = 500
_USER_BATCH_MAX_ROWS = 500
_FRONTEND_HOST_HEADER = "x-deeptutor-frontend-host"
_AUTH_RUNTIME_SETTINGS = load_auth_settings()
PRIVATE_LOGIN_HOSTS = frozenset(
    str(host).lower().rstrip(".") for host in _AUTH_RUNTIME_SETTINGS.get("private_login_hosts", [])
)


# Only a frontend proxy on an explicitly trusted peer may assert the browser
# host. Never derive this identity from Host or X-Forwarded-* on a direct API call.
# The frontend's incoming Host is meaningful only when its public ingress
# rejects forged private hosts and direct access to its raw listener.
def _trusted_proxy_ips() -> frozenset[str]:
    raw = os.environ.get("AUTH_TRUSTED_FRONTEND_PROXY_IPS", "127.0.0.1,::1")
    trusted: set[str] = set()
    for item in raw.split(","):
        try:
            trusted.add(str(ipaddress.ip_address(item.strip())))
        except ValueError:
            continue
    return frozenset(trusted)


TRUSTED_FRONTEND_PROXY_IPS = _trusted_proxy_ips()


def _cookie_attrs(request: Request) -> dict:
    """Host-only cookies use matching attributes for issuance and deletion."""
    return {
        "key": _COOKIE_NAME,
        "httponly": True,
        "samesite": "lax",
        "secure": True,
        "path": "/",
    }


def _check_cookie_origin(request: Request, authorization: str | None, cookie: str | None) -> None:
    if (
        not cookie
        or _bearer_token_from_header(authorization)
        or request.method
        in {
            "GET",
            "HEAD",
            "OPTIONS",
        }
    ):
        return
    origin = request.headers.get("origin")
    if origin is None:
        try:
            referer = urlsplit(request.headers.get("referer", ""))
            if (
                referer.scheme in {"http", "https"}
                and referer.hostname
                and referer.username is None
                and referer.password is None
            ):
                # Accessing port rejects malformed authority values.
                referer.port
                origin = f"{referer.scheme}://{referer.netloc}"
        except ValueError:
            origin = None
    if not browser_origin_allowed(origin):
        raise HTTPException(status_code=403, detail="Request Origin is not allowed")


def _issue_application_session(user_id: str, **device_binding: str) -> str:
    try:
        return issue_session(user_id, **device_binding)
    except Unauthenticated as exc:
        raise HTTPException(
            status_code=401,
            detail="Account or device session is no longer active",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        raise HTTPException(status_code=503, detail="Application sessions are unavailable") from exc


def _request_frontend_host(request: Request) -> str:
    peer = request.client.host if request.client else ""
    try:
        peer_ip = str(ipaddress.ip_address(peer))
    except ValueError:
        return ""
    if peer_ip not in TRUSTED_FRONTEND_PROXY_IPS:
        return ""
    raw = request.headers.get(_FRONTEND_HOST_HEADER, "")
    try:
        return canonical_host(raw)
    except HandoffError:
        return ""


def _require_private_frontend(request: Request) -> None:
    """Restrict credential endpoints only when private hosts are configured."""

    if not PRIVATE_LOGIN_HOSTS:
        return
    host = _request_frontend_host(request)
    if is_loopback_host(host) or host in PRIVATE_LOGIN_HOSTS:
        return
    logger.warning(
        "Credential endpoint refused for non-private frontend host policy",
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Sign-in is only available from a private DeepTutor origin",
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _require_oidc() -> None:
    pass


def _oidc_cookie(response: Response, key: str, value: str | None, ttl: int = 600) -> None:
    attributes = dict(key=key, secure=True, httponly=True, samesite="lax", path="/")
    if value is None:
        response.delete_cookie(**attributes)
    else:
        response.set_cookie(value=value, max_age=ttl, **attributes)


def _oidc_headers(response: Response) -> None:
    _no_store(response)
    response.headers["Referrer-Policy"] = "no-referrer"


class AccountConfigResponse(BaseModel):
    account_backend: Literal["casdoor"]
    oidc_enabled: bool


class LogoutResponse(BaseModel):
    ok: bool
    continuation_url: str | None = None
    sso_cookie_may_remain: bool | None = None


@router.get("/config", response_model=AccountConfigResponse)
def account_config(response: Response) -> AccountConfigResponse:
    _no_store(response)
    return AccountConfigResponse(account_backend="casdoor", oidc_enabled=True)


@router.get("/oidc/login")
def oidc_login(request: Request, next: str = "/") -> Response:
    _require_oidc()
    try:
        location, binding = oidc.client().begin(next)
    except (oidc.OIDCRejected, Denied, OSError, sqlite3.Error):
        raise HTTPException(
            400,
            "Unable to start unified account login",
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            },
        ) from None
    response = RedirectResponse(location, status_code=303)
    _oidc_cookie(response, oidc.LOGIN_COOKIE, binding)
    _oidc_headers(response)
    return response


@router.get("/oidc/callback")
def oidc_callback(request: Request) -> Response:
    _require_oidc()
    try:
        if (
            len(request.query_params.getlist("state")) != 1
            or len(request.query_params.getlist("code")) != 1
            or "error" in request.query_params
        ):
            raise oidc.OIDCRejected("Invalid callback parameters")
        token, target = oidc.client().complete(
            request.query_params["code"],
            request.query_params["state"],
            request.cookies.get(oidc.LOGIN_COOKIE, ""),
        )
        # Before the new cookie leaves: a late answer to the earlier login must not
        # renew it over this one and put the browser back into that account.
        if replaced := request.cookies.get(_COOKIE_NAME):
            revoke_session(replaced)
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(value=token, max_age=session_ttl_seconds(), **_cookie_attrs(request))
    except UserStoreUnavailable:
        response = HTMLResponse(
            "Account service is temporarily unavailable. Please try again later.", status_code=503
        )
    except (oidc.OIDCRejected, Denied, Unauthenticated, OSError, sqlite3.Error, RuntimeError):
        response = HTMLResponse(
            "Unified account login was rejected. Please sign in again.", status_code=400
        )
    _oidc_cookie(response, oidc.LOGIN_COOKIE, None)
    _oidc_headers(response)
    return response


@router.get("/oidc/logout/continue")
def oidc_logout_continue(request: Request) -> Response:
    _require_oidc()
    try:
        if len(request.query_params.getlist("state")) != 1:
            raise oidc.OIDCRejected("Invalid logout state")
        binding = request.cookies.get(oidc.LOGOUT_COOKIE, "")
        transaction = oidc_state.consume("logout", request.query_params["state"], binding)
        config = oidc.OIDCConfig.from_env()
        id_token = oidc_state.decrypt(
            base64.b64decode(transaction["encrypted_id_token"]),
            "id_token:" + transaction["user_id"],
        )
        state = oidc_state.create("logout_return", binding, {}, ttl=120)
        location = (
            config.issuer.rstrip("/")
            + "/api/logout?"
            + urlencode(
                {
                    "id_token_hint": id_token,
                    "post_logout_redirect_uri": config.post_logout_uri,
                    "state": state,
                }
            )
        )
        response = RedirectResponse(location, status_code=303)
        _oidc_cookie(response, oidc.LOGOUT_COOKIE, binding, ttl=120)
    except (oidc.OIDCRejected, ValueError, KeyError, OSError, sqlite3.Error):
        response = HTMLResponse(
            "Logout continuation is invalid or expired. Local logout is complete; the SSO cookie may remain.",
            status_code=400,
        )
        _oidc_cookie(response, oidc.LOGOUT_COOKIE, None)
    _oidc_headers(response)
    return response


@router.get("/oidc/logout/callback")
def oidc_logout_callback(request: Request) -> Response:
    _require_oidc()
    try:
        if len(request.query_params.getlist("state")) != 1:
            raise oidc.OIDCRejected("Invalid logout state")
        oidc_state.consume(
            "logout_return",
            request.query_params["state"],
            request.cookies.get(oidc.LOGOUT_COOKIE, ""),
        )
        response = RedirectResponse("/login", status_code=303)
    except oidc.OIDCRejected:
        response = HTMLResponse(
            "Invalid or expired logout state. Local logout is complete; the SSO cookie may remain.",
            status_code=400,
        )
    _oidc_cookie(response, oidc.LOGOUT_COOKIE, None)
    _oidc_headers(response)
    return response


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class LoginRequest(BaseModel):
    """Payload for the POST /login endpoint."""

    username: str
    password: str


class DeviceLoginRequest(BaseModel):
    """Payload for the built-in device-credential login endpoint."""

    pairing_code: str = Field(min_length=8, max_length=128)
    pin: str = Field(min_length=6, max_length=6)


class DeviceCredentialCreateRequest(BaseModel):
    """Admin payload for issuing a local ordinary-user device credential."""

    user_id: str = Field(min_length=1, max_length=64)
    device_name: str = Field(min_length=1, max_length=80)
    expires_in_days: int = Field(ge=1, le=365)
    daily_limit_minutes: int = Field(ge=5, le=1440)


class RegisterRequest(BaseModel):
    """Payload for the POST /register endpoint."""

    username: str
    password: str

    @field_validator("username")
    @classmethod
    def username_valid(cls, v: str) -> str:
        import re

        v = v.strip()
        if not v:
            raise ValueError("Username or email cannot be empty")
        # Accept standard email addresses or plain usernames.
        #
        # Usernames may be written in Chinese: deployments that create
        # accounts from a staff roster use real names like "于冬阳", and the
        # ASCII-only charset rejected every one of them. CJK-only names allow
        # two characters (张伟) where Latin usernames require three (abc).
        email_re = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
        plain_re = re.compile(r"^[A-Za-z0-9_\-.]{3,64}$")
        cjk_re = re.compile(r"^[\u4e00-\u9fff]{2,64}$")
        if not (email_re.match(v) or plain_re.match(v) or cjk_re.match(v)):
            raise ValueError("Enter a valid email address or username")
        return v

    @field_validator("password")
    @classmethod
    def password_valid(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


class SessionHandoffCreateRequest(BaseModel):
    """Private request that starts a one-time public handoff."""

    public_origin: str = Field(min_length=8, max_length=2048)


class SessionHandoffExchangeRequest(BaseModel):
    """Public request that trades a pairing code for a JWE ticket."""

    code: str = Field(min_length=16, max_length=256)


class SessionHandoffCompleteRequest(BaseModel):
    """Public request that trades a JWE ticket for the normal cookie."""

    ticket: str = Field(min_length=32, max_length=8192)


class ChangePasswordRequest(BaseModel):
    """Payload for the PUT /profile/password endpoint."""

    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def new_password_valid(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


class DisplayNameRequest(BaseModel):
    """Payload for the PUT /profile/display-name endpoint."""

    display_name: str = Field(max_length=200)


class AdminResetPasswordRequest(BaseModel):
    """Payload for the admin PUT /users/{username}/password endpoint."""

    new_password: str

    @field_validator("new_password")
    @classmethod
    def new_password_valid(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        return v


class SetRoleRequest(BaseModel):
    """Payload for the PUT /users/{username}/role endpoint."""

    role: str

    @field_validator("role")
    @classmethod
    def role_valid(cls, v: str) -> str:
        # Validate against the same whitelist the identity store enforces so
        # the API layer and the storage layer share a single source of truth;
        # a hardcoded subset here would 422 roles the store itself accepts.
        from deeptutor.multi_user.models import VALID_ROLES

        if v not in VALID_ROLES:
            raise ValueError(f"Role must be one of {sorted(VALID_ROLES)}")
        return v


class AdminCreateUserRequest(RegisterRequest):
    """Admin user-creation payload.

    ``display_name`` is optional and follows the self-service validation.
    """

    display_name: str | None = Field(default=None, max_length=200)


class AdminBatchDeleteRequest(BaseModel):
    """Usernames for an admin-initiated batch deletion."""

    usernames: list[str] = Field(min_length=1, max_length=_USER_BATCH_MAX_ROWS)

    @field_validator("usernames")
    @classmethod
    def usernames_valid(cls, value: list[str]) -> list[str]:
        usernames: list[str] = []
        for raw_username in value:
            username = raw_username.strip()
            if not username:
                raise ValueError("Usernames cannot be empty")
            if username not in usernames:
                usernames.append(username)
        if not usernames:
            raise ValueError("At least one username is required")
        return usernames


class AuthStatusResponse(BaseModel):
    """Response body for the GET /status endpoint."""

    enabled: bool
    authenticated: bool
    user_id: str | None = None
    username: str | None = None
    role: str | None = None
    is_admin: bool = False
    avatar: str = ""
    display_name: str | None = None


class UserInfo(BaseModel):
    """Single user record returned by the GET /users and /profile endpoints."""

    id: str = ""
    username: str
    role: str
    created_at: str
    disabled: bool = False
    avatar: str = ""
    display_name: str | None = None
    must_change_password: bool = False
    can_change_password: bool = False


# Markers settable through PUT /profile. Image markers ("img:<version>") are
# managed exclusively by the upload endpoint so users cannot point their
# avatar at a file that was never validated.
_ICON_MARKER_RE = re.compile(r"^icon:[a-z0-9-]{1,32}:[a-z0-9-]{1,32}$")

# User ids are generated as "u_<uuid hex>" (plus the "local-admin" /
# "env-admin" sentinels); reject anything else before it reaches the
# filesystem layer.
_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class UpdateProfileRequest(BaseModel):
    """Payload for the PUT /profile endpoint."""

    avatar: str

    @field_validator("avatar")
    @classmethod
    def avatar_valid(cls, v: str) -> str:
        v = v.strip()
        if v and not _ICON_MARKER_RE.match(v):
            raise ValueError("Avatar must be empty or 'icon:<name>:<color>'")
        return v


# ---------------------------------------------------------------------------
# Shared helper — extract token from cookie or Bearer header
# ---------------------------------------------------------------------------


def _bearer_token_from_header(authorization: str | None) -> str | None:
    """Parse ``Authorization: Bearer <token>`` without using ``HTTPBearer``.

    ``HTTPBearer`` is a class-based dependency whose ``__call__`` is annotated
    ``request: Request``. FastAPI doesn't inject a Request into WebSocket
    dependency resolution, which makes ``HTTPBearer`` raise ``TypeError`` the
    moment a router with this dep mounts a WS endpoint. Doing the parse by
    hand keeps ``require_auth`` HTTP/WS-symmetric.
    """
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        token = parts[1].strip()
        return token or None
    return None


def _extract_token(authorization: str | None, dt_token: str | None) -> str | None:
    return _bearer_token_from_header(authorization) or dt_token


# ---------------------------------------------------------------------------
# Dependencies — reusable auth guards for other routers
# ---------------------------------------------------------------------------


def _install_current_user(payload: TokenPayload | None) -> _CtxToken:
    """Install the request-local current-user ContextVar from an auth result.

    Single point of truth for ``payload → CurrentUser`` so HTTP and WebSocket
    entry points resolve the same stored account. A missing or unknown
    identity raises Unauthenticated.

    Returns the ContextVar reset token. HTTP callers ignore it (the request
    ends with the task, so the var is GC'd with the task context). WebSocket
    callers keep it and call ``reset_current_user`` in their ``finally`` block,
    because a WS connection outlives the dependency-resolution task.

    ⚠ Invariant: every authenticated entry point MUST call this before the
    handler runs. Unscoped account access is denied.
    """
    user = user_from_token_payload(payload)
    return set_current_user(user)


def _offer_renewal(request: Request, authorization: str | None, cookie: str | None) -> None:
    """Let the response renew a browser's session; bearer clients keep their token."""
    if cookie and _bearer_token_from_header(authorization) is None:
        request.scope.setdefault("state", {})["renewable_session"] = (
            cookie,
            _cookie_attrs(request),
        )


async def require_auth(
    authorization: str | None = Header(default=None, alias="Authorization"),
    dt_token: str | None = Cookie(default=None, alias=_COOKIE_NAME),
    request: Request = None,
) -> TokenPayload | None:
    """
    FastAPI dependency that requires a valid stored account.

    Accepts the JWT from either:
      - Authorization: Bearer <token> header
      - dt_token cookie

    ``Header`` and ``Cookie`` are kept here in place of ``HTTPBearer`` so the
    function stays usable from WebSocket call sites that don't go through
    FastAPI's standard HTTP request lifecycle.

    Returns the authenticated TokenPayload.
    Raises HTTP 401 if the token is missing or invalid.

    Declared ``async def`` so the ``set_current_user`` call runs in the same
    asyncio context as the endpoint. A sync dependency is dispatched via
    ``anyio.to_thread.run_sync``, which executes the function in a worker
    thread under a *copy* of the request context; any ``ContextVar.set``
    inside that thread is discarded when the thread returns, leaving the
    endpoint to read the unset default. That regression was the root cause
    of #481.
    """
    token = _extract_token(authorization, dt_token)
    if request is not None:
        _check_cookie_origin(request, authorization, dt_token)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    payload = decode_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        _install_current_user(payload)
        user = user_from_token_payload(payload)
        payload = replace(payload, username=user.username, role=user.role)
    except Unauthenticated as exc:
        raise HTTPException(
            status_code=401,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    if request is not None and request.scope.get("state", {}).get("stream_guard"):
        from deeptutor.access.streams import bind_session

        try:
            bind_session(request.scope, token, payload.user_id)
        except Unauthenticated:
            raise HTTPException(
                status_code=401, detail="Application session is no longer active"
            ) from None
    if request is not None:
        _offer_renewal(request, authorization, dt_token)
    _install_request_workspace(request)
    return payload


async def optional_auth(
    request: Request,
) -> TokenPayload | None:
    """Resolve a session when one is present, without rejecting anonymous callers.

    Public bootstrap endpoints need to know whether the caller has an account
    so they can distinguish "this account has no language preference yet" from
    a login page with no account at all. Invalid or absent tokens are simply
    anonymous; they never turn a public read into a 401.

    Reads the request directly (rather than declaring ``Authorization``/cookie
    parameters) so the public endpoint's OpenAPI contract does not advertise
    auth inputs it accepts but does not require.
    """
    authorization = request.headers.get("authorization")
    dt_token = request.cookies.get(_COOKIE_NAME)
    _check_cookie_origin(request, authorization, dt_token)
    token = _extract_token(authorization, dt_token)
    payload = decode_token(token) if token else None
    if payload is not None:
        try:
            _install_current_user(payload)
            from deeptutor.access.streams import bind_session

            if request.scope.get("state", {}).get("stream_guard"):
                bind_session(request.scope, token, payload.user_id)
        except Unauthenticated:
            return None
        _offer_renewal(request, authorization, dt_token)
    return payload


def _install_request_workspace(request) -> None:
    from deeptutor.services.workspace.context import install_workspace_scope
    from deeptutor.services.workspace.models import WorkspaceError

    headers = getattr(request, "headers", {})
    params = getattr(request, "query_params", {})
    header = headers.get("x-deeptutor-workspace")
    query = params.get("dt_workspace")
    if header is not None and query is not None and header != query:
        raise HTTPException(status_code=400, detail="Conflicting workspace scopes.")
    try:
        path = getattr(getattr(request, "url", None), "path", "")
        from deeptutor.services.workspace.context import resolve_workspace_scope
        from deeptutor.services.workspace.knowledge import library_request, library_viewer

        library_request.set(
            path.startswith(("/api/knowledge-bases", "/ws/knowledge-bases"))
            and params.get("resource_library") == "true"
        )
        library_viewer.set(
            resolve_workspace_scope(header if header is not None else query).workspace_id
            if library_request.get() and (header is not None or query is not None)
            else None
        )
        from deeptutor.services.skill.runtime import library_workspace

        skill_workspace = (
            params.get("skill_workspace", "") if path.startswith("/api/skills") else ""
        )
        library_workspace.set(skill_workspace)
        catalog_management = library_request.get() or path.startswith(
            ("/api/skills", "/api/space/mcp")
        )
        management = path.startswith(
            ("/api/settings", "/api/auth", "/api/multi-user", "/api/task-board", "/api/calendar")
        )
        selected = install_workspace_scope(
            None if management or catalog_management else header if header is not None else query
        )
        if skill_workspace:
            from deeptutor.services.workspace import get_content_workspace_service

            service = get_content_workspace_service()
            service.validate_chat_binding(
                skill_workspace,
                existing=getattr(request, "method", "GET") in {"GET", "HEAD", "OPTIONS"},
            )
        if (
            not management
            and selected.archived
            and getattr(request, "method", "GET") not in {"GET", "HEAD", "OPTIONS"}
        ):
            raise WorkspaceError("Restore this workspace before changing its data.")
        # Management/migration requests acquire their own exclusive lease.
        task_board_request = path == "/api/task-board" or path.startswith("/api/task-board/")
        if getattr(request, "method", None) is not None and (
            not management
            or (task_board_request and path != "/api/task-board/events")
            or (path.startswith("/api/calendar/") and path != "/api/calendar/stream")
        ):
            from deeptutor.services.workspace.activity import acquire_activity

            state = getattr(request, "state", None)
            if state is not None and getattr(state, "workspace_activity", None) is None:
                state.workspace_activity = acquire_activity()
    except WorkspaceError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class _WsAuthFailed:
    """Sentinel: ws_require_auth failed and closed the WebSocket."""


ws_auth_failed: _WsAuthFailed = _WsAuthFailed()


async def ws_require_auth(ws: WebSocket) -> _CtxToken | _WsAuthFailed:
    """Authenticate a WebSocket connection and set the user ContextVar.

    Must be called **before** ``ws.accept()`` so the server can reject
    unauthenticated upgrades cleanly.

    Also installs the upgrade request's ``Accept-Language`` for the socket's
    task. The HTTP middleware never sees a websocket scope, so without this a
    fresh account whose browser has not finished persisting its language
    (or any turn path that omits an explicit language) would fall back to
    English mid-conversation. Context variables are copied into tasks spawned
    from this one, so subscriptions and turn workers inherit the header.

    Returns a ContextVar reset token on success, or ``ws_auth_failed``
    on failure (the WebSocket is already closed — the caller should
    ``return`` immediately). Every refusal is logged with its reason. Only
    ``TRY_AGAIN_LATER`` reaches the browser as a code, see ``StreamGuardMiddleware``.

    Usage::

        user_token = await ws_require_auth(ws)
        if user_token is ws_auth_failed:
            return
        await ws.accept()
        try:
            ...
        finally:
            reset_current_user(user_token)
    """
    from deeptutor.access.streams import TRY_AGAIN_LATER, bind_session

    async def refuse(code: int, reason: str) -> _WsAuthFailed:
        logger.info("websocket refused code=%s reason=%s", code, reason)
        await ws.close(code=code)
        return ws_auth_failed

    token = (
        _bearer_token_from_header(ws.headers.get("authorization"))
        or ws.query_params.get("token")
        or ws.cookies.get(_COOKIE_NAME)
    )
    origin = ws.headers.get("origin")
    origin_allowed = origin is None or browser_origin_allowed(origin)
    try:
        payload = decode_token(token) if token else None
        user_token = _install_current_user(payload)
    except UserStoreUnavailable:
        # Not 4001: the session itself may still be valid.
        if not origin_allowed:
            return await refuse(4003, "origin")
        return await refuse(TRY_AGAIN_LATER, "account_store")
    except Unauthenticated:
        return await refuse(4001, "unauthenticated" if token else "no_token")
    if not origin_allowed:
        reset_current_user(user_token)
        return await refuse(4003, "origin")
    from deeptutor.services.settings.interface_settings import (
        set_request_accept_language,
    )

    # Not reset explicitly: this runs in the socket's own task, and the value
    # must stay visible for the whole connection rather than just the upgrade.
    set_request_accept_language(ws.headers.get("accept-language"))
    try:
        _install_request_workspace(ws)
    except HTTPException:
        reset_current_user(user_token)
        return await refuse(4004, "workspace")
    scope = getattr(ws, "scope", {})
    if scope.get("state", {}).get("stream_guard"):
        try:
            bind_session(scope, token, payload.user_id)
        except Unauthenticated:
            reset_current_user(user_token)
            return await refuse(4001, "session")
    return user_token


async def require_admin(
    payload: TokenPayload | None = Depends(require_auth),
) -> TokenPayload:
    """
    FastAPI dependency that requires the caller to be an admin.

    Raises HTTP 403 if the authenticated user is not an admin.

    ``async def`` mirrors ``require_auth`` so the dependency chain stays on
    the event loop and the user ContextVar set by ``require_auth`` is visible
    to the endpoint.
    """
    if payload is None or payload.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return payload


# ---------------------------------------------------------------------------
# Public endpoints (no auth required)
# ---------------------------------------------------------------------------


@router.get("/openai-codex/callback")
async def receive_codex_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> HTMLResponse:
    headers = {"Cache-Control": "no-store"}
    try:
        callback_state = state if len(request.query_params.getlist("state")) == 1 else None
        await deliver_codex_oauth_callback(code, callback_state, error)
    except CodexAuthError as exc:
        return HTMLResponse(
            (
                "<!doctype html><title>DeepTutor Codex</title>"
                "<p>Authentication could not be received. Return to DeepTutor and try again.</p>"
            ),
            status_code=exc.http_status,
            headers=headers,
        )
    return HTMLResponse(
        (
            "<!doctype html><title>DeepTutor Codex</title>"
            "<p>Authentication received. You can return to DeepTutor.</p>"
        ),
        headers=headers,
    )


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status(
    authorization: str | None = Header(default=None, alias="Authorization"),
    dt_token: str | None = Cookie(default=None, alias=_COOKIE_NAME),
) -> AuthStatusResponse:
    """Return whether auth is enabled and whether the current request is authenticated."""
    token = _extract_token(authorization, dt_token)
    payload = decode_token(token) if token else None
    avatar = ""
    display_name: str | None = None
    if payload is not None:
        info = get_user_info(payload.username)
        if info:
            avatar = str(info.get("avatar") or "")
            display_name = DisplayNameField.read(info)
    return AuthStatusResponse(
        enabled=True,
        authenticated=payload is not None,
        user_id=payload.user_id if payload else None,
        username=payload.username if payload else None,
        role=payload.role if payload else None,
        is_admin=payload.role == "admin" if payload else False,
        avatar=avatar,
        display_name=display_name,
    )


@router.post("/device/heartbeat")
async def device_heartbeat(
    request: Request,
    response: Response,
    payload: TokenPayload | None = Depends(require_auth),
) -> dict:
    """Refresh a device lease and account bounded daily usage."""

    if payload is None or not payload.device_credential_id or not payload.device_session_nonce_hash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This session does not use a device credential.",
        )
    try:
        device = heartbeat_device_credential(
            payload.device_credential_id,
            user_id=payload.user_id,
            session_nonce_hash=payload.device_session_nonce_hash,
        )
    except ValueError:
        response.delete_cookie(**_cookie_attrs(request))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Device session is no longer active",
        ) from None
    return {"ok": not device.pop("limit_reached"), **device}


@router.post("/logout", response_model=LogoutResponse, response_model_exclude_unset=True)
async def logout(request: Request, response: Response) -> dict:
    """Revoke the selected session before clearing its browser cookie."""
    authorization = request.headers.get("authorization")
    cookie = request.cookies.get(_COOKIE_NAME)
    _check_cookie_origin(request, authorization, cookie)
    token = _extract_token(authorization, cookie)
    material = None
    if token:
        material = revoke_and_take_id_token(token)
    _no_store(response)
    response.delete_cookie(**_cookie_attrs(request))
    _oidc_headers(response)
    result = {"ok": True, "continuation_url": None, "sso_cookie_may_remain": True}
    if material:
        try:
            binding = secrets.token_urlsafe(32)
            handle = oidc_state.create(
                "logout",
                binding,
                {
                    "user_id": material[0],
                    "encrypted_id_token": base64.b64encode(material[1]).decode(),
                },
                ttl=120,
            )
            _oidc_cookie(response, oidc.LOGOUT_COOKIE, binding, ttl=120)
            result["continuation_url"] = "/api/auth/oidc/logout/continue?" + urlencode(
                {"state": handle}
            )
        except (oidc.OIDCRejected, OSError, sqlite3.Error):
            # The local revocation is already committed even if continuation setup fails.
            pass
    return result


# ---------------------------------------------------------------------------
# Profile endpoints (any authenticated user, self-service)
# ---------------------------------------------------------------------------

_AVATAR_MAX_BYTES = 1 * 1024 * 1024
_AVATAR_MEDIA_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


def _sniff_image(data: bytes) -> str | None:
    """Detect a supported raster image format from its magic bytes.

    The uploaded filename and Content-Type are attacker-controlled, so the
    stored extension (and the media type served back) is derived from the
    bytes alone. SVG is deliberately unsupported — serving user-supplied SVG
    is a stored-XSS vector.
    """
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _require_profile_identity(payload: TokenPayload | None) -> TokenPayload:
    """Shared guard for the self-service profile endpoints."""
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated.",
        )
    return payload


@router.get("/profile", response_model=UserInfo)
async def get_profile(
    payload: TokenPayload | None = Depends(require_auth),
) -> UserInfo:
    """Return the current user's own account info."""
    current = _require_profile_identity(payload)
    info = get_user_info(current.username)
    if info is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return UserInfo(**info, can_change_password=True)


@router.put("/profile/display-name")
async def update_display_name(
    body: DisplayNameRequest,
    payload: TokenPayload | None = Depends(require_auth),
) -> dict:
    """Set or clear the current user's display name.

    This is a self-service endpoint: it resolves the account exactly like the
    other ``/profile/*`` routes. A token whose account has disappeared gets 404.
    """
    current = _require_profile_identity(payload)
    try:
        normalized = DisplayNameField.normalize(body.display_name)
    except InvalidDisplayName as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    from deeptutor.multi_user.identity import set_display_name

    record = set_display_name(current.username, normalized)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return {"ok": True, "display_name": DisplayNameField.read(record)}


@router.put("/profile")
async def update_profile(
    body: UpdateProfileRequest,
    payload: TokenPayload | None = Depends(require_auth),
) -> dict:
    """Update the current user's own avatar marker (icon choice or reset).

    Only the validated ``icon:<name>:<color>`` form (or empty string) is
    accepted here; ``img:`` markers are owned by the upload endpoint.
    """
    current = _require_profile_identity(payload)
    if not set_avatar(current.username, body.avatar):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    # The marker no longer references an uploaded image, so drop the file.
    from deeptutor.multi_user.identity import delete_avatar_file

    if current.user_id and _USER_ID_RE.match(current.user_id):
        delete_avatar_file(current.user_id)
    return {"ok": True, "avatar": body.avatar}


@router.put("/profile/avatar")
async def upload_avatar(
    file: UploadFile = File(...),
    payload: TokenPayload | None = Depends(require_auth),
) -> dict:
    """Upload an avatar image for the current user.

    The client is expected to crop/resize before uploading; the server only
    enforces a size cap and validates the format by magic bytes.
    """
    current = _require_profile_identity(payload)
    if not current.user_id or not _USER_ID_RE.match(current.user_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot store an avatar for this account.",
        )
    info = get_user_info(current.username)
    if info is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    data = await file.read(_AVATAR_MAX_BYTES + 1)
    if len(data) > _AVATAR_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="Avatar image is too large (max 1 MB).",
        )
    ext = _sniff_image(data)
    if ext is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Avatar must be a PNG, JPEG or WebP image.",
        )

    from deeptutor.multi_user.identity import save_avatar_file

    # Bump the version embedded in the marker so clients cache-bust the URL.
    previous = str(info.get("avatar") or "")
    version = 1
    if previous.startswith("img:"):
        try:
            version = int(previous.split(":", 1)[1]) + 1
        except ValueError:
            version = 1
    marker = f"img:{version}"

    save_avatar_file(current.user_id, data, ext)
    if not set_avatar(current.username, marker):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    logger.info(f"User '{current.username}' uploaded a new avatar ({ext}, {len(data)} bytes)")
    return {"ok": True, "avatar": marker}


@router.delete("/profile/avatar")
async def remove_avatar(
    payload: TokenPayload | None = Depends(require_auth),
) -> dict:
    """Remove the current user's uploaded avatar image and reset the marker."""
    current = _require_profile_identity(payload)
    from deeptutor.multi_user.identity import delete_avatar_file

    if current.user_id and _USER_ID_RE.match(current.user_id):
        delete_avatar_file(current.user_id)
    set_avatar(current.username, "")
    return {"ok": True, "avatar": ""}


@router.get("/avatar/{user_id}")
async def get_avatar_image(
    user_id: str,
    _: TokenPayload | None = Depends(require_auth),
) -> FileResponse:
    """Serve a stored avatar image. Any authenticated user may view avatars
    (they appear in the admin table and next to the viewer's own profile)."""
    if not _USER_ID_RE.match(user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found")

    from deeptutor.multi_user.identity import get_avatar_file

    target = get_avatar_file(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found")

    media_type = _AVATAR_MEDIA_TYPES.get(target.suffix.lstrip("."), "application/octet-stream")
    headers = {
        # Private user content; the marker version in the URL handles busting.
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    }
    return FileResponse(path=str(target), media_type=media_type, headers=headers)


# ---------------------------------------------------------------------------
# Admin-only endpoints
# ---------------------------------------------------------------------------


@router.put("/profile/password", status_code=status.HTTP_200_OK)
async def change_password(
    body: ChangePasswordRequest,
    payload: TokenPayload | None = Depends(require_auth),
) -> dict:
    """Change the current user's own password.

    The current password is required so that a stolen session alone cannot
    take the account over. Password changes preserve existing sessions;
    their fixed expiry and explicit revocation still apply.
    """
    current = _require_profile_identity(payload)

    from deeptutor.multi_user.identity import get_user
    from deeptutor.multi_user.identity import set_password as _set_password
    from deeptutor.services.auth import hash_password, verify_password

    record = get_user(current.username)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if not verify_password(body.current_password, record.get("hash", "")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )
    if body.current_password == body.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must differ from the current password",
        )

    if _set_password(current.username, hash_password(body.new_password)) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    from deeptutor.multi_user.identity import set_must_change_password

    set_must_change_password(current.username, False)
    logger.info(f"User '{current.username}' changed their password")
    return {"ok": True}


@router.get("/devices")
async def list_devices(
    user_id: str | None = None,
    include_revoked: bool = False,
    _: TokenPayload = Depends(require_admin),
) -> dict:
    """List local device credential metadata without credential secrets."""

    credentials = list_device_credentials(user_id=user_id, include_revoked=include_revoked)
    users = {str(user.get("id") or ""): str(user.get("username") or "") for user in list_users()}
    return {
        "devices": [
            {**device, "username": users.get(device["user_id"], "")} for device in credentials
        ]
    }


@router.delete("/devices/{device_credential_id}")
async def revoke_device(
    device_credential_id: str,
    current: TokenPayload = Depends(require_admin),
) -> dict:
    device = revoke_device_credential(
        device_credential_id,
        revoked_by=str(current.user_id if current else ""),
    )
    if device is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device credential not found",
        )
    log_admin_action(
        "device_credential_revoke",
        target_user_id=device["user_id"],
        summary={"device_credential_id": device["id"]},
    )
    return {"device": device, "ok": True}


@router.get("/users", response_model=list[UserInfo])
async def get_users(_: TokenPayload = Depends(require_admin)) -> list[UserInfo]:
    """List all registered users. Requires admin role."""
    return [UserInfo(**u) for u in list_users()]


def _require_local_account(current: TokenPayload) -> tuple[str, dict]:
    """Resolve a self-service request to its authenticated local account."""
    account = get_user_by_id(current.user_id)
    if account is None or account[0] != current.username:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return account


@router.get("/profile/about_me", response_model=AboutMe)
async def get_current_about_me(current: TokenPayload = Depends(require_auth)) -> AboutMe:
    """Return the authenticated account's saved 关于我."""
    _require_local_account(current)
    value = get_about_me(current.username)
    if value is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return AboutMe.model_validate(value)


@router.put("/profile/about_me", response_model=AboutMe)
async def put_current_about_me(
    body: AboutMe,
    current: TokenPayload = Depends(require_auth),
) -> AboutMe:
    """Replace only the authenticated account's 关于我, preserving its text exactly."""
    _require_local_account(current)
    updated = set_about_me(current.username, body.model_dump())
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    log_usage(
        "about_me",
        current.user_id,
        "self_update",
        {"address_length": len(body.address), "free_text_length": len(body.free_text)},
    )
    return AboutMe.model_validate(updated)


def _validation_message(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors():
        location = ".".join(str(item) for item in error.get("loc", ()))
        parts.append(f"{location or 'row'}: {error.get('msg', 'Invalid value')}")
    return "; ".join(parts)


def _create_admin_user(
    body: AdminCreateUserRequest,
    current: TokenPayload | None,
) -> dict:
    """Create one ordinary account through the shared admin provision path."""
    actor = current.username if current else "local"

    try:
        display_name = AdminCreateDisplayName.resolve(body.display_name)
    except InvalidDisplayName as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    folded_name = body.username.strip().lower()
    if any(str(item.get("username") or "").lower() == folded_name for item in list_users()):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username already taken")

    try:
        stored_username = add_user(body.username, body.password)
    except UsernameConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Username already taken"
        ) from exc
    created = next(
        (item for item in list_users() if item.get("username") == stored_username),
        None,
    )
    user_id = str(created.get("id") or "") if created else ""
    role = str(created.get("role") or "user") if created else "user"

    if role != "user":
        delete_user(stored_username)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Only non-admin users can be provisioned by this endpoint.",
        )

    try:
        stored_display_name = AdminCreateDisplayName.apply(stored_username, display_name)
    except DisplayNameRecordMissing as exc:
        # The record vanished between creation and the name write (e.g. a
        # concurrent delete); report it like the self-service route does.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found") from exc

    from deeptutor.multi_user.identity import set_must_change_password

    set_must_change_password(stored_username, True)
    logger.info(
        "Admin '%s' created user '%s' (role=%r)",
        actor,
        stored_username,
        role,
    )
    return {
        "ok": True,
        "user_id": user_id,
        "username": stored_username,
        "role": role,
        "is_admin": False,
        "must_change_password": True,
        "display_name": stored_display_name,
    }


@router.post("/users", status_code=status.HTTP_201_CREATED)
async def admin_create_user(
    body: AdminCreateUserRequest,
    current: TokenPayload = Depends(require_admin),
) -> dict:
    """Admin-only: create one ordinary user account."""
    return _create_admin_user(body, current)


@router.post("/users/import")
async def admin_import_users(
    file: UploadFile = File(...),
    current: TokenPayload = Depends(require_admin),
) -> dict:
    """Admin-only: provision ordinary users from a CSV file.

    The response is row-oriented so one invalid record does not erase the
    context of the valid records around it. Passwords are never returned.
    """
    content = await file.read(_USER_IMPORT_MAX_BYTES + 1)
    await file.close()
    if len(content) > _USER_IMPORT_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="User import file exceeds 2 MB.",
        )
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User import must be a UTF-8 CSV file.",
        ) from exc

    reader = csv.DictReader(io.StringIO(text, newline=""))
    fieldnames = [str(name or "").strip().lower() for name in reader.fieldnames or []]
    expected = ["username", "password"]
    if fieldnames != expected:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="CSV header must be exactly: username,password",
        )
    # DictReader keeps the original header spelling as dictionary keys.
    reader.fieldnames = expected

    parsed: list[tuple[int, AdminCreateUserRequest, str]] = []
    results: list[dict] = []
    rows = list(reader)
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="User import file contains no user rows.",
        )
    if len(rows) > _USER_IMPORT_MAX_ROWS:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"User import cannot exceed {_USER_IMPORT_MAX_ROWS} rows.",
        )
    for row_number, row in enumerate(rows, start=2):
        username = str(row.get("username") or "").strip()
        if row.get(None):
            results.append(
                {
                    "row": row_number,
                    "username": username[:100],
                    "ok": False,
                    "error": "Row has more values than the CSV header.",
                }
            )
            continue
        try:
            body = AdminCreateUserRequest(
                username=username,
                password=str(row.get("password") or ""),
            )
        except ValidationError as exc:
            results.append(
                {
                    "row": row_number,
                    "username": username[:100],
                    "ok": False,
                    "error": _validation_message(exc),
                }
            )
            continue
        parsed.append((row_number, body, username[:100]))

    for row_number, body, username in parsed:
        try:
            created = _create_admin_user(body, current)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, str) else "Failed to create user"
            results.append({"row": row_number, "username": username, "ok": False, "error": detail})
        except Exception:
            logger.exception("Admin user import failed for row %s", row_number)
            results.append(
                {
                    "row": row_number,
                    "username": username,
                    "ok": False,
                    "error": "Failed to create user.",
                }
            )
        else:
            results.append({"row": row_number, "username": username, "ok": True, "user": created})

    results.sort(key=lambda result: result["row"])
    created_count = sum(1 for result in results if result["ok"])
    failed_count = len(results) - created_count
    logger.info(
        "Admin '%s' imported users: %s created, %s failed",
        current.username if current else "local",
        created_count,
        failed_count,
    )
    return {
        "ok": failed_count == 0,
        "created_count": created_count,
        "failed_count": failed_count,
        "results": results,
    }


def _delete_admin_user(username: str, current: TokenPayload | None) -> tuple[int, str]:
    if current and username == current.username:
        return 400, "You cannot delete your own account"

    # Capture the id before the record disappears so the avatar file can go too.
    info = get_user_info(username)

    from deeptutor.access.provisioning import ProvisioningError

    try:
        removed = delete_user(username)
    except ProvisioningError as exc:
        return 503, str(exc)
    if not removed:
        return 404, "User not found"

    user_id = str(info.get("id") or "") if info else ""
    if user_id and _USER_ID_RE.match(user_id):
        from deeptutor.multi_user.identity import delete_avatar_file

        delete_avatar_file(user_id)

    actor = current.username if current else "local"
    logger.info("Admin '%s' deleted user '%s'", actor, username)
    return 200, ""


@router.delete("/users/{username}", status_code=status.HTTP_200_OK)
async def remove_user(
    username: str,
    current: TokenPayload = Depends(require_admin),
) -> dict:
    """Delete a user. Admins cannot delete their own account."""
    status_code, detail = await asyncio.to_thread(_delete_admin_user, username, current)
    if status_code != 200:
        raise HTTPException(status_code=status_code, detail=detail)
    return {"ok": True}


@router.post("/users/batch-delete")
async def batch_remove_users(
    body: AdminBatchDeleteRequest,
    current: TokenPayload = Depends(require_admin),
) -> dict:
    """Delete selected users and report each outcome separately."""
    results: list[dict] = []
    for username in body.usernames:
        _status_code, detail = await asyncio.to_thread(_delete_admin_user, username, current)
        results.append({"username": username, "ok": not detail, "error": detail or None})

    deleted_count = sum(1 for result in results if result["ok"])
    failed_count = len(results) - deleted_count
    logger.info(
        "Admin '%s' batch-deleted users: %s deleted, %s failed",
        current.username if current else "local",
        deleted_count,
        failed_count,
    )
    return {
        "ok": failed_count == 0,
        "deleted_count": deleted_count,
        "failed_count": failed_count,
        "results": results,
    }


@router.put("/users/{username}/role", status_code=status.HTTP_200_OK)
async def update_user_role(
    username: str,
    body: SetRoleRequest,
    current: TokenPayload = Depends(require_admin),
) -> dict:
    """Change a user's role. Admins cannot change their own role."""
    if current and username == current.username:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot change your own role",
        )

    updated = set_role(username, body.role)
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    logger.info(
        f"Admin '{current.username if current else 'local'}' set '{username}' role to {body.role!r}"
    )
    return {"ok": True, "username": username, "role": body.role}


@router.put("/users/{username}/password", status_code=status.HTTP_200_OK)
async def admin_reset_password(
    username: str,
    body: AdminResetPasswordRequest,
    current: TokenPayload = Depends(require_admin),
) -> dict:
    """Reset another account's password (admin only).

    Intended for colleagues who forgot theirs. An admin changing their own
    password should use PUT /profile/password, which also checks the old one.
    """

    from deeptutor.multi_user.identity import set_must_change_password
    from deeptutor.multi_user.identity import set_password as _set_password
    from deeptutor.services.auth import hash_password

    if _set_password(username, hash_password(body.new_password)) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    set_must_change_password(username, True)
    logger.info(
        f"Admin '{current.username if current else 'local'}' reset the password for '{username}'"
    )
    return {"ok": True, "username": username}
