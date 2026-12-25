# MIT-licensed project file (not derived from DeepTutor sources).
"""Serve a built static web interface from the API process, behind the sign-in check.

Off unless ``GRADUS_STATIC_DIR`` names the build output. What the build must provide:

* ``index.html``, returned for every page address;
* ``assets/``, holding only files whose names contain a content hash;
* ``build-id.json`` as ``{"build": "<id>"}``, the id compiled into the pages. An open
  page compares it with its own to notice a new release.

Its ``/login`` page must limit how often it goes on to the unified login by itself. A
session that is refused straight away is sent there, and would otherwise loop.
"""

import logging
import mimetypes
import os
from pathlib import Path
import stat
from urllib.parse import quote, urlencode

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Match, Route
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from deeptutor.api.routers.auth import AUTH_COOKIE_NAME, receive_codex_oauth_callback
from deeptutor.multi_user import oidc
from deeptutor.services.auth import decode_token

logger = logging.getLogger(__name__)

STATIC_DIR_ENV = "GRADUS_STATIC_DIR"
_CODEX_CALLBACK = "/auth/callback"
_BACKEND_PATHS = ("/api", "/ws", "/files", "/health", "/internal", _CODEX_CALLBACK)
_LOGIN_PATH = "/login"
_RETIRED_PAGES = frozenset({"/partners/groups"})
_MOVED_PAGES = ("/books", "/mastery")
# Library names are part of these addresses and may contain dots.
_DOTTED_PAGES = "/knowledge-bases/"
_LOGIN_STARTED_COOKIE = "__Host-gradus_login_started"
_LOGIN_LOOP_SECONDS = 15
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "SAMEORIGIN",
    "Referrer-Policy": "same-origin",
}


def _within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def is_backend_path(path: str) -> bool:
    """Whether the API owns *path*; such a path never gets a page, not even as a 404."""
    return any(_within(path, prefix) for prefix in _BACKEND_PATHS)


class _StaticPages(Route):
    """Every address the API does not own, including FastAPI's ``/`` and ``/docs``."""

    def __init__(self, root: Path):
        super().__init__("/{path:path}", self._respond, methods=["GET"], include_in_schema=False)
        self._index = root / "index.html"
        self._build_id = root / "build-id.json"
        self._files = StaticFiles(directory=root)

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and is_backend_path(scope["path"]):
            return Match.NONE, {}
        return super().matches(scope)

    # Not async: it reads files and the session database, so it belongs in a worker thread.
    def _respond(self, request: Request) -> Response:
        response = self._answer(request)
        response.headers.update(_SECURITY_HEADERS)
        return response

    def _answer(self, request: Request) -> Response:
        path = request.scope["path"]
        if path == "/":
            return _redirect(_with_query("/chat", request), 307)
        if any(_within(path, moved) for moved in _MOVED_PAGES):
            return _redirect(_with_query("/learning" + quote(path), request), 301)
        if path in _RETIRED_PAGES:
            return _not_found()
        if path == "/build-id":
            return self._current_build(request)
        if (file := self._file(path, request)) is not None:
            return file
        # A missing script answered with a page would fail as a confusing syntax error.
        if (
            "." in path.rsplit("/", 1)[-1]
            and not path.startswith(_DOTTED_PAGES)
            and path != "/index.html"
        ):
            return _not_found()
        if not _within(path, _LOGIN_PATH) and not _signed_in(request):
            return _to_login(request)
        return FileResponse(self._index, headers={"Cache-Control": "no-store"})

    def _file(self, path: str, request: Request) -> Response | None:
        try:
            # Refuses anything that resolves outside the directory, symbolic links included.
            found, status = self._files.lookup_path(path.lstrip("/"))
            if status is None or not stat.S_ISREG(status.st_mode):
                return None
            # The page itself must pass the sign-in check, however its address is spelled.
            if os.path.samefile(found, self._index):
                return None
        except (OSError, ValueError):
            return None
        response = self._files.file_response(found, status, request.scope)
        hashed = path.startswith("/assets/")
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if hashed else "no-cache"
        )
        return response

    def _current_build(self, request: Request) -> Response:
        # A signed-out page must not reload itself: that would lose what is typed in it.
        if not _signed_in(request):
            return JSONResponse(
                {"detail": "Not authenticated"}, 401, headers={"Cache-Control": "no-store"}
            )
        if not self._build_id.is_file():
            return _not_found()
        return FileResponse(self._build_id, headers={"Cache-Control": "no-store"})


def _signed_in(request: Request) -> bool:
    token = request.cookies.get(AUTH_COOKIE_NAME)
    return bool(token) and decode_token(token) is not None


def _to_login(request: Request) -> Response:
    try:
        target = oidc.return_target(_with_query(quote(request.scope["path"]), request))
    except oidc.OIDCRejected:
        target = "/"
    query = urlencode({"next": target})
    # Coming back signed out this soon means the new session was not accepted. Casdoor would
    # sign the browser in again at once, without end; the login page limits its retries.
    if _LOGIN_STARTED_COOKIE in request.cookies:
        return _redirect(f"{_LOGIN_PATH}?{query}", 302)
    response = _redirect(f"/api/auth/oidc/login?{query}", 302)
    response.set_cookie(
        _LOGIN_STARTED_COOKIE,
        "1",
        max_age=_LOGIN_LOOP_SECONDS,
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return response


def _with_query(path: str, request: Request) -> str:
    query = request.scope["query_string"].decode("latin-1")
    return f"{path}?{query}" if query else path


def _redirect(location: str, status_code: int) -> Response:
    # Relative on purpose: behind a proxy that ends TLS, an absolute one would say http.
    headers = {"Location": quote(location, safe=":/%#?=@[]!$&'()*+,;")}
    if status_code != 301:
        headers["Cache-Control"] = "no-store"
    return Response(status_code=status_code, headers=headers)


def _not_found() -> Response:
    return PlainTextResponse("Not Found", 404, headers={"Cache-Control": "no-store"})


def mount_static_pages(app: FastAPI) -> bool:
    """Serve the interface named by ``GRADUS_STATIC_DIR``; return whether it is set.

    Raises:
        RuntimeError: The directory or its ``index.html`` does not exist.
    """
    configured = os.environ.get(STATIC_DIR_ENV, "").strip()
    if not configured:
        return False
    root = Path(configured).resolve()
    if not root.is_dir():
        raise RuntimeError(f"{STATIC_DIR_ENV} is not a directory: {root}")
    if not (root / "index.html").is_file():
        raise RuntimeError(f"{STATIC_DIR_ENV} has no index.html: {root}")
    if not (root / "build-id.json").is_file():
        logger.warning(
            "%s has no build-id.json; open pages will not notice new releases", STATIC_DIR_ENV
        )
    # Slim images have no system MIME table, and with nosniff a wrong type is not corrected.
    mimetypes.add_type("image/webp", ".webp")
    mimetypes.add_type("font/woff2", ".woff2")
    app.add_api_route(
        _CODEX_CALLBACK, receive_codex_oauth_callback, methods=["GET"], include_in_schema=False
    )
    app.router.routes.insert(0, _StaticPages(root))
    logger.info("Serving the web interface from %s", root)
    return True
