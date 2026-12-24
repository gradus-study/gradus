"""Real cloud transports for the fallback engines (not exercised by the tests).

MinerU (``/api/v4``, batch upload) and Paddle (AI Studio async jobs).  Output is converted
with the shared converters in ``scripts/rescan/vendors`` (``MinerUVlmConverter.convert_dir``,
``PaddleVlConverter.convert_job``) so the pages and the archived payloads are exactly those of
the rescan pipeline.

Rules: the token is used only in the ``Authorization`` header; it is never logged, never put
in a result or an exception message (errors carry the exception type plus a short, sanitized
message: query strings and token-like values are removed).  No file name leaves the machine
(the upload is named ``document.pdf``).  HTTP 401/403 and the vendors' token error codes are
``auth_failed``.

TLS: every request uses an explicit context.  A valid ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` is
honoured; otherwise the certifi bundle that httpx already uses is loaded (a uv-managed CPython
on NixOS has no usable system CA path of its own).  Verification is never disabled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import gzip
import hashlib
import http.client
import io
import json
import logging
import math
import os
from pathlib import Path
import socket
import ssl
import tempfile
import threading
import time
from typing import Any, Callable, Sequence
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

from deeptutor.services.llm.openai_http_client import sanitize_invalid_ssl_env

from .cloud_types import CloudError, CloudResult
from .scripts_path import ensure_scripts_importable
from .split import page_count

logger = logging.getLogger(__name__)

UPLOAD_NAME = "document.pdf"
AUTH_HTTP = (401, 403)
#: response and result bounds
MAX_JSON_BYTES = 16 << 20
MAX_DOWNLOAD_BYTES = 1 << 30
MAX_ZIP_MEMBERS = 20_000
MAX_ZIP_TOTAL_BYTES = 4 << 30


class _AuthFailed(Exception):
    pass


class _HttpStatus(RuntimeError):
    def __init__(self, code: int) -> None:
        super().__init__(f"HTTP {code}")
        self.code = code


class _JobRefused(RuntimeError):
    """The vendor answered with an error of its own instead of the state of the job."""


def _is_temporary(exc: Exception) -> bool:
    """Whether the job may still be fine although this request for it failed.

    Answers that are cut short or not the documented JSON come from a proxy or an overloaded
    service, not from the job.
    """
    if isinstance(exc, _HttpStatus):
        return exc.code >= 500 or exc.code in (408, 425, 429)
    return isinstance(
        exc,
        (
            OSError,
            http.client.HTTPException,
            ValueError,
            LookupError,
            TypeError,
            AttributeError,
            zipfile.BadZipFile,
        ),
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: a request carrying ``Authorization`` must not be re-sent elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


class _TlsContext:
    """The CA bundle for the cloud transports (verification always on)."""

    @staticmethod
    def build() -> ssl.SSLContext:
        sanitize_invalid_ssl_env()
        if os.environ.get("SSL_CERT_FILE") or os.environ.get("SSL_CERT_DIR"):
            context = ssl.create_default_context()
        else:
            try:
                import certifi

                context = ssl.create_default_context(cafile=certifi.where())
            except (ImportError, OSError, ssl.SSLError):
                context = ssl.create_default_context()
        context.verify_mode = ssl.CERT_REQUIRED
        context.check_hostname = True
        return context


_TLS_CONTEXT = _TlsContext.build()
_OPENER = urllib.request.build_opener(
    _NoRedirect(), urllib.request.HTTPSHandler(context=_TLS_CONTEXT)
)
_REDIRECT_OPENER = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_TLS_CONTEXT))


def _read_capped(resp: Any, limit: int) -> bytes:
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("response too large")
    return data


def _check_stop(stop: Callable[[], bool] | None) -> None:
    if stop is not None and stop():
        raise RuntimeError("stopped")


def _json_request(
    method: str, url: str, token: str, body: Any = None, timeout: float = 120.0
) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(_read_capped(resp, MAX_JSON_BYTES))
    except urllib.error.HTTPError as exc:
        if exc.code in AUTH_HTTP:
            raise _AuthFailed() from None
        raise _HttpStatus(exc.code) from None


def _put_raw(url: str, data: bytes, timeout: float = 300.0) -> None:
    """PUT raw bytes without a Content-Type header (the presigned URL signature requires that)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.netloc, timeout=timeout, context=_TLS_CONTEXT
        )
    else:
        conn = http.client.HTTPConnection(parts.netloc, timeout=timeout)
    try:
        path = parts.path + ("?" + parts.query if parts.query else "")
        conn.putrequest("PUT", path, skip_accept_encoding=True)
        conn.putheader("Content-Length", str(len(data)))
        conn.endheaders()
        conn.send(data)
        resp = conn.getresponse()
        resp.read()
        if resp.status >= 300:
            raise RuntimeError(f"HTTP {resp.status}")
    finally:
        conn.close()


def _download(
    url: str,
    timeout: float = 300.0,
    headers: dict[str, str] | None = None,
    limit: int = MAX_DOWNLOAD_BYTES,
) -> bytes:
    """GET with a size cap.  With ``headers`` (auth) redirects are refused; a result URL without
    auth may redirect (presigned storage), and then no credential travels with it."""
    req = urllib.request.Request(url, headers=headers or {})
    opener = _OPENER if headers else _REDIRECT_OPENER
    try:
        with opener.open(req, timeout=timeout) as resp:
            return _read_capped(resp, limit)
    except urllib.error.HTTPError as exc:
        if exc.code in AUTH_HTTP:
            raise _AuthFailed() from None
        raise _HttpStatus(exc.code) from None


def _safe_extract(data: bytes, target: Path) -> None:
    root = target.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_MEMBERS:
            raise RuntimeError("result zip has too many members")
        if sum(max(0, i.file_size) for i in infos) > MAX_ZIP_TOTAL_BYTES:
            raise RuntimeError("result zip is too large uncompressed")
        for info in infos:
            dest = (root / info.filename).resolve()
            if dest != root and root not in dest.parents:
                raise RuntimeError("zip member escapes the result directory")
        archive.extractall(root)


def _download_result(url: str) -> bytes:
    """The result of a finished job, from a link that expires and never carries the token."""
    try:
        return _download(url)
    except (_AuthFailed, _HttpStatus) as exc:
        # The next look at the job brings a new link.
        raise ConnectionError(f"result link refused: {exc}") from None


class _Poller:
    #: Longest pause after repeated failures; a broken result may be hundreds of megabytes.
    MAX_PAUSE_S = 60.0
    #: After so many :class:`_JobRefused` the vendor means it, e.g. that it has no such job.
    MAX_REFUSALS = 4

    def __init__(self, poll_s: float, timeout_s: float, stop: Callable[[], bool] | None) -> None:
        self.poll_s = poll_s
        self.deadline = time.monotonic() + timeout_s
        self.stop = stop

    def until(self, look: Callable[[], Any]) -> Any:
        """Repeat ``look`` until it returns something; temporary failures only cost time.

        The job is paid for, so it is given up only if it failed, the key was refused or the time
        is over.
        """
        pause = self.poll_s
        refusals = 0
        while True:
            self.wait(pause)
            try:
                found = look()
            except Exception as exc:
                refusals += isinstance(exc, _JobRefused)
                if refusals >= self.MAX_REFUSALS or not (
                    isinstance(exc, _JobRefused) or _is_temporary(exc)
                ):
                    raise
                logger.warning("asking for a running OCR job failed: %s", CloudError.describe(exc))
                pause = min(2 * pause, self.MAX_PAUSE_S)
                continue
            if found is not None:
                return found
            pause, refusals = self.poll_s, 0

    def wait(self, pause_s: float) -> None:
        end = min(time.monotonic() + pause_s, self.deadline)
        while time.monotonic() < end:
            if self.stop is not None and self.stop():
                raise RuntimeError("stopped")
            time.sleep(min(0.5, max(0.0, end - time.monotonic())))
        if time.monotonic() >= self.deadline:
            raise TimeoutError("poll timeout")


class MinerUHttpTransport:
    """MinerU cloud v4 batch API (``MINERU_API_KEY``)."""

    #: ``convert`` takes ``resume`` and ``on_job_id``.
    resumable = True

    API = "https://mineru.net/api/v4"
    #: MinerU token errors (invalid / expired) answered with HTTP 200 and a business code
    AUTH_CODES = frozenset({"A0202", "A0211", -10001, -10002})
    #: Model service unavailable for now, and queue full.
    BUSY_CODES = frozenset({-60007, -60009})

    def __init__(
        self,
        *,
        model_version: str = "vlm",
        language: str = "ch",
        poll_s: float = 5.0,
        timeout_s: float = 1800.0,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        self.model_version = model_version
        self.language = language
        self.poll_s = poll_s
        self.timeout_s = timeout_s
        self.stop = stop

    def convert(
        self,
        pdf_path: Path,
        *,
        token: str,
        engine: str,
        resume: str | None = None,
        on_job_id: Callable[[str], None] | None = None,
    ) -> CloudResult:
        """``on_job_id`` gets the id of the job once it holds the file.

        With that id as ``resume`` a later call for the same file waits for the job instead of
        paying for a second one.
        """
        try:
            return self._convert(Path(pdf_path), token, resume, on_job_id)
        except _AuthFailed:
            return CloudResult(status="auth_failed", pages=None, error="auth_failed")
        except Exception as exc:
            return CloudResult(status="error", pages=None, error=CloudError.describe(exc))

    def _submit(self, pdf: Path, token: str) -> str:
        data = pdf.read_bytes()
        body = {
            "files": [
                {
                    "name": UPLOAD_NAME,
                    "data_id": hashlib.sha256(data).hexdigest()[:16],
                    "is_ocr": True,
                }
            ],
            "model_version": self.model_version,
            "enable_formula": True,
            "enable_table": True,
            "language": self.language,
        }
        _check_stop(self.stop)
        applied = _json_request("POST", f"{self.API}/file-urls/batch", token, body)
        code = applied.get("code")
        if code in self.AUTH_CODES:
            raise _AuthFailed()
        if code != 0:
            raise RuntimeError(f"apply code {code}")
        batch_id = applied["data"]["batch_id"]
        _check_stop(self.stop)
        _put_raw(applied["data"]["file_urls"][0], data)
        return batch_id

    def _convert(
        self,
        pdf: Path,
        token: str,
        resume: str | None,
        on_job_id: Callable[[str], None] | None,
    ) -> CloudResult:
        n = page_count(pdf)
        batch_id = resume or self._submit(pdf, token)
        if on_job_id is not None and not resume:
            on_job_id(batch_id)
        ensure_scripts_importable()
        from scripts.rescan.vendors.mineru import MinerUVlmConverter

        with tempfile.TemporaryDirectory(prefix="mineru-") as tmp:

            def look() -> bool | None:
                answer = _json_request(
                    "GET", f"{self.API}/extract-results/batch/{batch_id}", token
                )
                if answer.get("code") in self.AUTH_CODES:
                    raise _AuthFailed()
                if answer.get("code") in self.BUSY_CODES:
                    raise ConnectionError(f"busy, code {answer['code']}")
                if answer.get("code", 0) != 0 or not answer.get("data"):
                    raise _JobRefused(f"poll code {answer.get('code')}")
                result = answer["data"]["extract_result"][0]
                if result.get("state") == "failed":
                    raise RuntimeError("parse failed")
                if result.get("state") != "done":
                    return None
                _safe_extract(_download_result(result["full_zip_url"]), Path(tmp))
                return True

            _Poller(self.poll_s, self.timeout_s, self.stop).until(look)
            converted = MinerUVlmConverter().convert_dir(
                Path(tmp),
                page_map=list(range(n)),
                meta={"batch_id": batch_id, "model": self.model_version},
            )
        return CloudResult(
            status="ok",
            pages=[(cp.page_index, cp.record, cp.payload) for cp in converted],
            error=None,
        )


class PaddleHttpTransport:
    """PaddleOCR-VL on AI Studio, async job API (``PADDLE_OCR_TOKEN``)."""

    #: ``convert`` takes ``resume`` and ``on_job_id``.
    resumable = True

    BASE = "https://paddleocr.aistudio-app.com"
    OPTIONAL_PAYLOAD = {
        "useDocOrientationClassify": False,
        "useDocUnwarping": False,
        "useChartRecognition": False,
    }

    def __init__(
        self,
        *,
        model: str = "PaddleOCR-VL-1.6",
        poll_s: float = 5.0,
        timeout_s: float = 1800.0,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        self.model = model
        self.poll_s = poll_s
        self.timeout_s = timeout_s
        self.stop = stop

    def convert(
        self,
        pdf_path: Path,
        *,
        token: str,
        engine: str,
        resume: str | None = None,
        on_job_id: Callable[[str], None] | None = None,
    ) -> CloudResult:
        """``resume`` and ``on_job_id`` as in :meth:`MinerUHttpTransport.convert`."""
        try:
            return self._convert(Path(pdf_path), token, resume, on_job_id)
        except _AuthFailed:
            return CloudResult(status="auth_failed", pages=None, error="auth_failed")
        except Exception as exc:
            return CloudResult(status="error", pages=None, error=CloudError.describe(exc))

    def _multipart(self, data: bytes) -> tuple[bytes, str]:
        boundary = uuid.uuid4().hex
        fields = {"model": self.model, "optionalPayload": json.dumps(self.OPTIONAL_PAYLOAD)}
        out = b""
        for key, value in fields.items():
            out += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        out += (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{UPLOAD_NAME}"\r\n'
                "Content-Type: application/pdf\r\n\r\n"
            ).encode()
            + data
            + f"\r\n--{boundary}--\r\n".encode()
        )
        return out, f"multipart/form-data; boundary={boundary}"

    def _submit(self, pdf: Path, token: str) -> str:
        body, content_type = self._multipart(pdf.read_bytes())
        req = urllib.request.Request(
            self.BASE + "/api/v2/ocr/jobs",
            data=body,
            method="POST",
            headers={"Authorization": f"bearer {token}", "Content-Type": content_type},
        )
        _check_stop(self.stop)
        try:
            with _OPENER.open(req, timeout=300) as resp:
                return json.loads(_read_capped(resp, MAX_JSON_BYTES))["data"]["jobId"]
        except urllib.error.HTTPError as exc:
            if exc.code in AUTH_HTTP:
                raise _AuthFailed() from None
            raise _HttpStatus(exc.code) from None

    def _convert(
        self,
        pdf: Path,
        token: str,
        resume: str | None,
        on_job_id: Callable[[str], None] | None,
    ) -> CloudResult:
        from deeptutor.utils import pdf_backend

        n = page_count(pdf)
        sizes = dict(enumerate(pdf_backend.page_sizes(pdf)))
        job_id = resume or self._submit(pdf, token)
        if on_job_id is not None and not resume:
            on_job_id(job_id)
        auth = {"Authorization": f"bearer {token}"}

        def look() -> list[dict] | None:
            answer = json.loads(
                _download(f"{self.BASE}/api/v2/ocr/jobs/{job_id}", timeout=120, headers=auth)
            )
            state = answer.get("data")
            if not state:
                raise _JobRefused(f"poll code {answer.get('code')}")
            if state.get("state") == "failed":
                raise RuntimeError("job failed")
            if state.get("state") != "done":
                return None
            raw = _download_result(state["resultUrl"]["jsonUrl"]).decode("utf-8")
            return [json.loads(line) for line in raw.splitlines() if line.strip()]

        lines = _Poller(self.poll_s, self.timeout_s, self.stop).until(look)
        ensure_scripts_importable()
        from scripts.rescan.vendors.paddle import PaddleVlConverter

        converted = PaddleVlConverter().convert_job(
            lines, page_map=list(range(n)), pdf_sizes_pt=sizes
        )
        return CloudResult(
            status="ok",
            pages=[(cp.page_index, cp.record, cp.payload) for cp in converted],
            error=None,
        )


@dataclass
class OvisJobResult:
    """Outcome of one ``/v1/jobs`` submission on the Gradus OCR HTTP service."""

    status: str  # ok | partial | cost_refused | budget_exhausted | auth_failed | stopped | timeout | error
    job_id: str | None
    books: dict[str, dict[str, Any]] = field(default_factory=dict)
    estimate_usd: float | None = None
    actual_usd: float | None = None
    error: str | None = None
    can_bisect: bool = False
    needs_reconcile: bool = False
    client_job_id: str | None = None
    #: why the job needs reconcile: ``cost`` (not settled) and/or ``results`` (not every
    #: submitted book is done and read; the service may still backfill books)
    reconcile: tuple[str, ...] = ()


class _OvisHttpError(Exception):
    def __init__(self, status: int, payload: Any) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.payload = payload


class _Stopped(RuntimeError):
    """``stop()`` became true during an Ovis request or wait."""

    def __init__(self) -> None:
        super().__init__("stopped")


_READ_CHUNK_BYTES = 65536


class _NotSent(TimeoutError):
    """The deadline was reached before the request was sent."""


class _Watchdog:
    """Shuts the request's socket down at an absolute monotonic ``end``.

    The urllib ``timeout`` bounds each socket operation only; header lines, chunk-size lines
    and trailers are read in loops of such operations.  The watchdog bounds the whole
    exchange: once ``end`` passes, the socket is shut down (any blocked read returns at once)
    and the request is reported as a ``TimeoutError``.
    """

    _local = threading.local()

    def __init__(self, end: float) -> None:
        self.end = end
        self.fired = False
        self._sock: Any = None
        self._lock = threading.Lock()
        self._timer = threading.Timer(max(0.0, end - time.monotonic()), self._fire)
        self._timer.daemon = True

    def __enter__(self) -> "_Watchdog":
        _Watchdog._local.current = self
        self._timer.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._timer.cancel()
        _Watchdog._local.current = None

    @classmethod
    def current(cls) -> "_Watchdog | None":
        return getattr(cls._local, "current", None)

    def attach(self, sock: Any) -> None:
        """Watch ``sock`` (the raw TCP socket, before any proxy CONNECT or TLS handshake)."""
        with self._lock:
            self._sock = sock
            fired = self.fired
        if fired:
            self._shutdown(sock)
            raise TimeoutError("request deadline")

    def _fire(self) -> None:
        with self._lock:
            self.fired = True
            sock = self._sock
        if sock is not None:
            self._shutdown(sock)

    @staticmethod
    def _shutdown(sock: Any) -> None:
        # the OS-level shutdown, also for an SSLSocket (its own shutdown() would drop the TLS
        # state under a reader in another thread); a blocked recv returns at once
        try:
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
        except OSError:
            pass


def _resolve(host: str, port: int, end: float) -> list[tuple[Any, ...]]:
    """``getaddrinfo`` bounded by ``end`` (it runs in a helper thread; a resolver that does
    not answer in time is abandoned)."""
    box: dict[str, Any] = {}

    def work() -> None:
        try:
            box["infos"] = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        except Exception as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=work, name="ovis-resolve", daemon=True)
    thread.start()
    thread.join(max(0.0, end - time.monotonic()))
    if thread.is_alive():
        raise TimeoutError("name resolution deadline")
    if "error" in box:
        raise box["error"]
    return list(box["infos"])


def _bounded_create_connection(
    address: tuple[str, int], timeout: Any = None, source_address: Any = None, *_: Any
) -> socket.socket:
    """``socket.create_connection`` under the request's absolute deadline: bounded name
    resolution, each address gets an equal share of the time left (a blackholed first
    address cannot use it all), and the raw socket is handed to the watchdog before connect,
    so a proxy CONNECT and the TLS handshake that follow are bounded too."""
    dog = _Watchdog.current()
    if dog is None:
        return socket.create_connection(address, timeout, source_address)
    host, port = address
    infos = _resolve(host, port, dog.end)
    last: OSError | None = None
    for index, (family, socktype, proto, _canon, sockaddr) in enumerate(infos):
        remaining = dog.end - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, socktype, proto)
        try:
            dog.attach(sock)
            sock.settimeout(remaining / (len(infos) - index))
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            sock.settimeout(max(0.001, dog.end - time.monotonic()))
            return sock
        except OSError as exc:
            last = exc
            sock.close()
    if dog.end - time.monotonic() <= 0 or last is None:
        raise TimeoutError("connect deadline")
    raise last


class _WatchedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _bounded_create_connection


class _WatchedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _bounded_create_connection

    def connect(self) -> None:
        """``HTTPSConnection.connect`` with the deadline kept across the TLS wrap: the
        handshake gets the time left as its timeout (CPython bounds the whole handshake by
        it), and the watchdog moves to the ``SSLSocket``, since the wrap detaches the raw
        socket it held."""
        http.client.HTTPConnection.connect(self)  # TCP (+ proxy CONNECT), raw socket watched
        dog = _Watchdog.current()
        if dog is not None:
            remaining = dog.end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("request deadline")
            self.sock.settimeout(remaining)
        server_hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=server_hostname)
        if dog is not None:
            self.sock.settimeout(max(0.001, dog.end - time.monotonic()))
            dog.attach(self.sock)


class _WatchedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_WatchedHTTPConnection, req)


class _WatchedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(_WatchedHTTPSConnection, req, context=_TLS_CONTEXT)


def _build_ovis_opener() -> urllib.request.OpenerDirector:
    """No redirects; every connection (resolve, connect, proxy CONNECT, TLS, headers, body)
    under the request's watchdog.  Proxies come from the environment as for urllib."""
    return urllib.request.build_opener(
        _NoRedirect(), _WatchedHTTPHandler(), _WatchedHTTPSHandler(context=_TLS_CONTEXT)
    )


_OVIS_OPENER = _build_ovis_opener()


def _read_bounded(
    resp: Any, limit: int, *, end: float, stop: Callable[[], bool] | None = None
) -> bytes:
    """Read a body in chunks, checking ``end`` (monotonic) and ``stop`` between chunks; the
    request's :class:`_Watchdog` bounds a chunk that blocks."""
    reader = getattr(resp, "read1", None) or resp.read
    chunks: list[bytes] = []
    total = 0
    while True:
        if stop is not None and stop():
            raise _Stopped()
        if end - time.monotonic() <= 0:
            raise TimeoutError("response read timeout")
        chunk = reader(min(_READ_CHUNK_BYTES, limit + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise RuntimeError("response too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def _usd(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    usd = float(value)
    return usd if math.isfinite(usd) and usd >= 0 else None


TERMINAL_STATES = frozenset(
    {"succeeded", "partial", "failed", "cancelled", "timeout", "needs_manual_reconcile"}
)


@dataclass
class _OvisJob:
    """What is known about one submission.  Every ``OvisJobResult`` is built by :meth:`result`.

    Once a create POST may have reached the service, the result carries ``client_job_id``
    (and ``job_id`` when known) and the reconcile reasons:

    - ``cost``: no terminal state with a settled ``actual_usd`` was seen (interim costs of a
      running job are never kept; ``actual_usd`` is None);
    - ``results``: not every submitted book is ``done`` and read.  ``done`` is the only book
      state that never changes: the service backfills ``pending`` and ``failed`` books of a
      terminal job from late results (gradus-ocr ``_reconcile_late_books_locked``).

    The transport never deletes a job; the service's retention removes it.
    """

    client_job_id: str
    #: sha256 of every submitted book
    submitted: tuple[str, ...] = ()
    #: a create POST has started (its ``client_job_id`` goes into the result)
    sent: bool = False
    #: a create POST may have created a job; sticky across retries
    maybe_created: bool = False
    job_id: str | None = None
    estimate_usd: float | None = None
    state: str = ""
    terminal: bool = False
    #: ``actual_usd`` of a terminal state the service reports as settled
    settled_usd: float | None = None
    #: the service flagged the job (``needs_manual_reconcile``); sticky
    server_reconcile: bool = False
    #: books reported ``done`` in any observed state, in order (``done`` never reverts)
    done: dict[str, None] = field(default_factory=dict)
    books: dict[str, dict[str, Any]] = field(default_factory=dict)

    def observe(self, body: dict[str, Any]) -> None:
        estimate = _usd(body.get("estimate_usd"))
        if estimate is not None:
            self.estimate_usd = estimate
        items = body.get("books")
        for item in items if isinstance(items, list) else []:
            sha = item.get("sha256") if isinstance(item, dict) else None
            if isinstance(sha, str) and sha and item.get("state") == "done":
                self.done.setdefault(sha, None)
        state = body.get("state")
        if isinstance(state, str):
            self.state = state
        if body.get("needs_manual_reconcile") is True or state == "needs_manual_reconcile":
            self.server_reconcile = True
        if state in TERMINAL_STATES:
            self.terminal = True
            actual = _usd(body.get("actual_usd"))
            if body.get("stop_unconfirmed") is not True and actual is not None:
                self.settled_usd = actual

    @property
    def settled(self) -> bool:
        return self.terminal and self.settled_usd is not None and not self.server_reconcile

    @property
    def unread(self) -> list[str]:
        return [sha for sha in self.done if sha not in self.books]

    @property
    def complete(self) -> bool:
        """Every submitted book is done and read: nothing more can come from this job."""
        expected = self.submitted or tuple(self.done)
        return self.terminal and bool(expected) and all(sha in self.books for sha in expected)

    @property
    def reconcile(self) -> tuple[str, ...]:
        if not self.maybe_created:
            return ()
        reasons = []
        if not self.settled:
            reasons.append("cost")
        if self.server_reconcile or not self.complete:
            reasons.append("results")
        return tuple(reasons)

    def result(self, status: str, error: str | None, *, can_bisect: bool = False) -> OvisJobResult:
        reasons = self.reconcile
        return OvisJobResult(
            status=status,
            job_id=self.job_id,
            books=dict(self.books),
            estimate_usd=self.estimate_usd,
            actual_usd=self.settled_usd if self.settled else None,
            error=error,
            can_bisect=can_bisect,
            needs_reconcile=bool(reasons),
            client_job_id=self.client_job_id if self.sent else None,
            reconcile=reasons,
        )


class OvisHttpTransport:
    """OvisOCR3 HTTP job API (``/v1/jobs``, ``GRADUS_OCR_URL`` + ``GRADUS_OCR_TOKEN``).

    Choke points: every request and its body go through :meth:`_request_json` (bounded by
    ``min(budget, deadline)`` through a :class:`_Watchdog`); every result is built by
    :meth:`_OvisJob.result`; every exit after the job id is known goes through :meth:`_finish`
    (cancel and settle when not terminal, read the done books); anything unexpected is caught
    once in :meth:`run_job`.

    No job is deleted in-band: the client cannot know here whether its caller will durably
    keep what it read.  The service removes a terminal job ``OCR_JOB_RETENTION_DAYS`` (default
    7) days after its last update; it never removes a non-terminal or
    ``needs_manual_reconcile`` job (gradus-ocr 152ac69, ``_cleanup_expired_locked``).
    """

    TERMINAL_STATES = TERMINAL_STATES
    RETRYABLE_HTTP = frozenset({429, 500, 502, 503, 504})
    #: create answers that show no job was created (auth, bad request, too large, refusal)
    CREATE_REJECTED_HTTP = frozenset({400, 401, 403, 413, 422, 429})
    MAX_POST_ATTEMPTS = 4
    #: 303 See Other hops followed for one request (Modal's long-running result URL)
    MAX_303_HOPS = 50

    def __init__(
        self,
        *,
        base_url: str,
        poll_s: float = 2.0,
        timeout_s: float = 1500.0,
        stop: Callable[[], bool] | None = None,
        retry_backoff_s: float = 1.0,
        request_timeout_s: float = 120.0,
        cancel_settle_s: float = 30.0,
        final_grace_s: float = 1.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.poll_s = poll_s
        self.timeout_s = timeout_s
        self.stop = stop
        self.retry_backoff_s = retry_backoff_s
        self.request_timeout_s = request_timeout_s
        self.cancel_settle_s = cancel_settle_s
        #: the cancel request may run this far past the deadline (cancel is what stops billing)
        self.final_grace_s = final_grace_s

    @staticmethod
    def _multipart(
        pdfs: Sequence[tuple[str, bytes]],
        *,
        client_job_id: str,
        max_usd: float,
        max_usd_worst: float,
        max_pages_per_call: int,
        max_containers: int,
        timeout_s: int,
    ) -> tuple[bytes, str]:
        boundary = uuid.uuid4().hex
        fields = {
            "client_job_id": client_job_id,
            "max_usd": str(max_usd),
            "max_usd_worst": str(max_usd_worst),
            "max_pages_per_call": str(int(max_pages_per_call)),
            "max_containers": str(int(max_containers)),
            "timeout_s": str(int(timeout_s)),
        }
        chunks: list[bytes] = []
        for key, value in fields.items():
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
            )
        for sha256, data in pdfs:
            filename = f"{sha256[:16]}.pdf" if sha256 else UPLOAD_NAME
            chunks.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n'
                    "Content-Type: application/pdf\r\n\r\n"
                ).encode()
            )
            chunks += [data, b"\r\n"]
        chunks.append(f"--{boundary}--\r\n".encode())
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    @staticmethod
    def _gunzip_capped(raw: bytes, limit: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
            while True:
                chunk = gz.read(min(65536, limit + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > limit:
                    raise RuntimeError("response too large")
        return b"".join(chunks)

    @staticmethod
    def _error_code(payload: Any) -> str | None:
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            code = payload["error"].get("code")
            if isinstance(code, str) and code:
                return code
        return None

    @staticmethod
    def _never_reached(exc: BaseException) -> bool:
        """The request provably never reached the service (refused connection, unknown host)."""
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        return isinstance(reason, (ConnectionRefusedError, socket.gaierror))

    def _stopped(self) -> bool:
        return self.stop is not None and bool(self.stop())

    def _request_json(
        self,
        method: str,
        path: str,
        token: str,
        *,
        budget_s: float,
        deadline: float,
        grace_s: float = 0.0,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        stop: Callable[[], bool] | None = None,
        accept_gzip: bool = False,
        max_bytes: int = MAX_JSON_BYTES,
        on_303: Callable[[], None] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """One exchange, body included, bounded by ``min(budget_s, deadline + grace_s - now)``.

        A 303 See Other to the same origin as ``base_url`` (Modal answers a request that runs
        past ~150 s with a result URL) is followed with GET, carrying the same Authorization,
        until another answer, under the same absolute end and at most ``MAX_303_HOPS`` hops;
        that answer is treated as the original request's.  A cross-origin 303, or one past
        the hop cap, is an ``_OvisHttpError(303)``.  ``on_303`` is called as soon as a 303
        arrives, before any hop (for a create: the POST reached the service).

        Raises ``_AuthFailed`` (401/403), ``_OvisHttpError`` (other HTTP errors), ``_Stopped``,
        ``TimeoutError``, or the transport / parse error; a 2xx body must be a JSON object.
        """
        end = min(time.monotonic() + budget_s, deadline + grace_s)
        if end - time.monotonic() <= 0:
            raise _NotSent("deadline reached")
        req_headers = {"Authorization": f"Bearer {token}", **(headers or {})}
        if accept_gzip:
            req_headers["Accept-Encoding"] = "gzip"
        url = f"{self.base_url}{path}"
        hops = 0
        while True:
            req = urllib.request.Request(url, data=data, method=method, headers=req_headers)
            redirected, location = False, None
            with _Watchdog(end) as dog:
                remaining = end - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("request deadline")
                try:
                    with _OVIS_OPENER.open(req, timeout=remaining) as resp:
                        status = int(resp.status)
                        if status == 303:
                            redirected, location = True, resp.headers.get("Location")
                        else:
                            encoding = (resp.headers.get("Content-Encoding") or "").lower()
                            raw = _read_bounded(resp, max_bytes, end=end, stop=stop)
                except urllib.error.HTTPError as exc:
                    if dog.fired:
                        raise TimeoutError("request deadline") from None
                    if exc.code in AUTH_HTTP:
                        raise _AuthFailed() from None
                    if exc.code == 303:
                        redirected = True
                        location = exc.headers.get("Location") if exc.headers else None
                        exc.close()
                    else:
                        payload: Any = None
                        try:
                            if exc.fp is not None:
                                err_raw = _read_bounded(exc, MAX_JSON_BYTES, end=end)
                                payload = json.loads(err_raw) if err_raw else None
                        except Exception:  # noqa: BLE001 - best-effort error body parse
                            payload = None
                        raise _OvisHttpError(int(exc.code), payload) from None
                except Exception as exc:
                    reason = exc.reason if isinstance(exc, urllib.error.URLError) else None
                    if dog.fired or isinstance(reason, TimeoutError):
                        raise TimeoutError("request deadline") from None
                    raise
                if dog.fired:  # the socket was shut down: what was read may be cut short
                    raise TimeoutError("request deadline")
            if not redirected:
                break
            if on_303 is not None:
                on_303()
            url = self._follow_303(url, location, hops)
            hops += 1
            method, data = "GET", None
            req_headers = {k: v for k, v in req_headers.items() if k.lower() != "content-type"}
            pause = min(0.1 * (2 ** min(hops - 1, 5)), 2.0, max(0.0, end - time.monotonic()))
            if stop is not None and stop():
                raise _Stopped()
            time.sleep(pause)
        if encoding == "gzip" and raw:
            raw = self._gunzip_capped(raw, max_bytes)
        if not raw:
            return status, {}
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("response is not a JSON object")
        return status, parsed

    def _follow_303(self, current: str, location: str | None, hops: int) -> str:
        """The URL a 303 sends us to, if it may carry our token (same scheme, host and port as
        ``base_url``) and the hop cap is not reached; ``_OvisHttpError(303)`` otherwise."""
        if not location or hops >= self.MAX_303_HOPS:
            raise _OvisHttpError(
                303, {"error": {"code": "redirect", "message": "303 not followed"}}
            )
        target = urllib.parse.urljoin(current, location)
        if _origin(target) != _origin(self.base_url):
            logger.warning("ocr_incremental: refused a cross-origin 303 from the Ovis service")
            raise _OvisHttpError(
                303, {"error": {"code": "cross_origin_redirect", "message": "not followed"}}
            )
        return target

    def _sleep(self, seconds: float, deadline: float) -> None:
        """Sleep up to ``seconds`` (never past ``deadline``), checking ``stop``."""
        end = min(time.monotonic() + max(0.0, seconds), deadline)
        while True:
            if self._stopped():
                raise _Stopped()
            remaining = end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    # -- phases ----------------------------------------------------------------------

    def _create(
        self, job: _OvisJob, body: bytes, content_type: str, token: str, deadline: float
    ) -> OvisJobResult | None:
        """POST ``/v1/jobs`` (same ``client_job_id`` on every retry); None once ``job_id`` is known."""
        last_error = "create failed"
        for attempt in range(self.MAX_POST_ATTEMPTS):
            if attempt:
                try:
                    self._sleep(self.retry_backoff_s * (2 ** (attempt - 1)), deadline)
                except _Stopped:
                    return job.result("stopped", "stopped")
            if self._stopped():
                return job.result("stopped", "stopped")
            if time.monotonic() >= deadline:
                return job.result("timeout", "poll timeout")
            job.sent = True
            try:
                _, created = self._request_json(
                    "POST",
                    "/v1/jobs",
                    token,
                    data=body,
                    headers={"Content-Type": content_type},
                    budget_s=max(self.request_timeout_s, 300.0),
                    deadline=deadline,
                    # a 303 means the POST reached the service: maybe created from here on,
                    # whatever a later hop answers (401, refused connection, DNS failure)
                    on_303=lambda: setattr(job, "maybe_created", True),
                )
            except _NotSent:
                return job.result("timeout", "poll timeout")
            except _AuthFailed:
                return job.result("auth_failed", "auth_failed")
            except _OvisHttpError as exc:
                code = self._error_code(exc.payload)
                if exc.status == 422:
                    if isinstance(exc.payload, dict):
                        job.estimate_usd = _usd(exc.payload.get("estimate_usd"))
                    if code == "budget_exhausted":
                        return job.result("budget_exhausted", "budget_exhausted")
                    return job.result("cost_refused", code or "cost_refused", can_bisect=True)
                if exc.status not in self.CREATE_REJECTED_HTTP and not (
                    exc.status == 503 and code == "busy"
                ):
                    job.maybe_created = True
                last_error = f"HTTP {exc.status}" + (f" ({code})" if code else "")
                if exc.status not in self.RETRYABLE_HTTP:
                    return job.result("error", last_error)
                continue
            except Exception as exc:  # noqa: BLE001 - lost, timed out, truncated or malformed answer
                if not self._never_reached(exc):
                    job.maybe_created = True
                last_error = CloudError.describe(exc)
                continue
            job_id = created.get("job_id")
            job.maybe_created = True
            if not isinstance(job_id, str) or not job_id:
                last_error = "missing job_id in 202 response"
                continue
            job.job_id = job_id
            job.observe({"estimate_usd": created.get("estimate_usd")})
            return None
        if time.monotonic() >= deadline:
            return job.result("timeout", "poll timeout")
        return job.result("error", last_error)

    def _poll(self, job: _OvisJob, token: str, deadline: float) -> OvisJobResult:
        """Poll the job to a terminal state; every way out goes through :meth:`_finish`."""
        while True:
            if self._stopped():
                return self._finish(job, token, deadline, "stopped", "stopped")
            if time.monotonic() >= deadline:
                return self._finish(job, token, deadline, "timeout", "poll timeout")
            try:
                _, body = self._request_json(
                    "GET",
                    f"/v1/jobs/{job.job_id}",
                    token,
                    budget_s=self.request_timeout_s,
                    deadline=deadline,
                    stop=self.stop,
                )
                if not isinstance(body.get("state"), str):
                    raise ValueError("job status without a state")
            except _Stopped:
                continue
            except _AuthFailed:
                return self._finish(job, token, deadline, "auth_failed", "auth_failed")
            except _OvisHttpError as exc:
                if exc.status not in self.RETRYABLE_HTTP:
                    code = self._error_code(exc.payload)
                    detail = f"HTTP {exc.status}" + (f" ({code})" if code else "")
                    return self._finish(job, token, deadline, "error", detail)
            except (OSError, http.client.HTTPException):
                pass  # lost, timed out or truncated poll: poll again until the deadline
            except Exception as exc:  # noqa: BLE001 - malformed status
                return self._finish(job, token, deadline, "error", CloudError.describe(exc))
            else:
                job.observe(body)
                if job.terminal or job.server_reconcile:
                    return self._finish(job, token, deadline, None, None)
            try:
                self._sleep(self.poll_s, deadline)
            except _Stopped:
                continue

    def _finish(
        self,
        job: _OvisJob,
        token: str,
        deadline: float,
        status: str | None,
        error: str | None,
    ) -> OvisJobResult:
        """The one exit once ``job_id`` is known.  ``status=None`` means the job reached a
        terminal state and the status comes from it.  ``stop`` is not checked here: the done
        books are paid for and are read within the deadline."""
        if not job.terminal:
            self._cancel_and_settle(job, token, deadline)
        errors, auth_failed = self._download_done(job, token, deadline)
        if job.reconcile:
            logger.warning(
                "ocr_incremental: job %s needs reconcile (%s)",
                job.job_id,
                ", ".join(job.reconcile),
            )
        if status is None:
            status, error = self._terminal_status(job, errors, auth_failed, deadline)
        return job.result(status, error)

    def _cancel_and_settle(self, job: _OvisJob, token: str, deadline: float) -> None:
        """Request cancel, then poll up to ``cancel_settle_s`` (within the deadline) for a
        terminal state.  Best-effort: whatever it learns goes into ``job``."""
        try:
            _, body = self._request_json(
                "POST",
                f"/v1/jobs/{job.job_id}/cancel",
                token,
                budget_s=min(self.request_timeout_s, 10.0),
                deadline=deadline,
                grace_s=self.final_grace_s,
            )
            if isinstance(body.get("state"), str):
                job.observe(body)
        except _AuthFailed:
            logger.warning("ocr_incremental: cancel of job %s: auth_failed", job.job_id)
            return
        except _OvisHttpError as exc:
            logger.warning("ocr_incremental: cancel of job %s: HTTP %s", job.job_id, exc.status)
            if exc.status == 404:
                return
        except Exception as exc:  # noqa: BLE001 - a status poll may still settle the job
            logger.warning(
                "ocr_incremental: cancel of job %s failed: %s", job.job_id, CloudError.describe(exc)
            )
        settle_end = min(time.monotonic() + max(0.0, self.cancel_settle_s), deadline)
        while not job.terminal and not job.server_reconcile:
            remaining = settle_end - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(self.poll_s, remaining))
            try:
                _, polled = self._request_json(
                    "GET",
                    f"/v1/jobs/{job.job_id}",
                    token,
                    budget_s=self.request_timeout_s,
                    deadline=settle_end,
                )
            except _AuthFailed:
                return
            except _OvisHttpError as exc:
                if exc.status not in self.RETRYABLE_HTTP:
                    return
                continue
            except Exception:  # noqa: BLE001 - best-effort settle poll
                continue
            if isinstance(polled.get("state"), str):
                job.observe(polled)

    def _download_done(self, job: _OvisJob, token: str, deadline: float) -> tuple[list[str], bool]:
        """Read every done book not read yet, within the deadline; returns (errors, auth_failed)."""
        errors: list[str] = []
        for sha in job.unread:
            if time.monotonic() >= deadline:
                errors.append(f"{sha[:12]}: download timeout")
                break
            try:
                _, book = self._request_json(
                    "GET",
                    f"/v1/jobs/{job.job_id}/books/{sha}",
                    token,
                    budget_s=self.request_timeout_s,
                    deadline=deadline,
                    accept_gzip=True,
                    max_bytes=MAX_DOWNLOAD_BYTES,
                )
            except _AuthFailed:
                errors.append(f"{sha[:12]}: auth_failed")
                return errors, True
            except Exception as exc:  # noqa: BLE001 - keep the books already read
                desc = CloudError.describe(exc)
                errors.append(f"{sha[:12]}: {desc}")
                logger.warning(
                    "ocr_incremental: failed to fetch book %s for job %s: %s", sha, job.job_id, desc
                )
                continue
            if book:
                job.books[sha] = book
            else:
                errors.append(f"{sha[:12]}: empty book")
        return errors, False

    def _terminal_status(
        self, job: _OvisJob, errors: list[str], auth_failed: bool, deadline: float
    ) -> tuple[str, str | None]:
        if job.server_reconcile:
            return "error", "needs_manual_reconcile"
        if auth_failed and not job.books:
            return "auth_failed", "auth_failed"
        if errors:
            if job.books:
                return "partial", "; ".join(errors)
            return ("timeout" if time.monotonic() >= deadline else "error"), "; ".join(errors)
        if job.state == "succeeded":
            return "ok", None
        if job.state == "partial":
            return "partial", None
        if job.state == "timeout":
            return "timeout", "timeout"
        if job.state == "cancelled":
            return ("stopped" if self._stopped() else "error"), "cancelled"
        return "error", f"job {job.state or 'failed'}"

    def run_job(
        self,
        pdfs: Sequence[tuple[str, bytes]],
        *,
        token: str,
        max_usd: float,
        max_usd_worst: float,
        max_pages_per_call: int,
        max_containers: int,
        timeout_s: int,
        wall_timeout_s: float | None = None,
        client_job_id: str | None = None,
        on_job_id: Callable[[str], None] | None = None,
    ) -> OvisJobResult:
        """Run one job; never raises.  The whole call is bounded by ``wall_timeout_s``
        (default ``timeout_s`` of the transport) plus ``final_grace_s``.

        ``client_job_id`` (a new one by default) is the service's idempotency key: a caller
        that recorded it before a crash passes it again to get the same job back.
        ``on_job_id`` is called once the service returned the ``job_id``; ``pdfs`` is not read
        after that, so a caller may empty the list to release its files."""
        job = _OvisJob(
            client_job_id=client_job_id or uuid.uuid4().hex,
            submitted=tuple(hashlib.sha256(data).hexdigest() for _, data in pdfs),
        )
        try:
            if self._stopped():
                return job.result("stopped", "stopped")
            wall = self.timeout_s if wall_timeout_s is None else wall_timeout_s
            deadline = time.monotonic() + wall
            body, content_type = self._multipart(
                pdfs,
                client_job_id=job.client_job_id,
                max_usd=max_usd,
                max_usd_worst=max_usd_worst,
                max_pages_per_call=max_pages_per_call,
                max_containers=max_containers,
                timeout_s=timeout_s,
            )
            refused = self._create(job, body, content_type, token, deadline)
            del body  # Waiting for the result may take 25 minutes.
            if refused is not None:
                return refused
            if on_job_id is not None and job.job_id:
                try:
                    on_job_id(job.job_id)
                except Exception:  # noqa: BLE001 - recording is the caller's; the job goes on
                    logger.exception("ocr_incremental: on_job_id callback failed")
            return self._poll(job, token, deadline)
        except Exception as exc:  # noqa: BLE001 - last resort: keep what is known about the job
            logger.warning("ocr_incremental: ovis job failed: %s", CloudError.describe(exc))
            return job.result("error", CloudError.describe(exc))
