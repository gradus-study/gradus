"""Engine chain for incremental OCR.

Order: OvisOCR3 on Modal (via the Gradus OCR HTTP job service ``/v1/jobs``) -> MinerU cloud ->
Paddle cloud -> manual (``needs_review``).  Each engine runs at most once per chain; later
engines see only the pages still open.  Few pages go to the cloud engines first
(:func:`route_by_size`), because OvisOCR3 has to start its GPU before the first page.

Secrets: cloud tokens are resolved by variable name at call time -- the admin settings store
first (``ocr_secrets.json``), then the process environment -- and handed to the transport
only.  OvisOCR3 reads ``GRADUS_OCR_URL`` and ``GRADUS_OCR_TOKEN`` from the environment.
Tokens are never logged or put in a notice or an error.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Any, Callable, Mapping, Protocol, Sequence
import uuid

from .cloud_types import CloudError, CloudResult
from .cloud_types import scrub as scrub
from .credentials import ALLOWED_NAMES as CREDENTIAL_NAMES
from .merge import (
    build_document,
    canonical_sha256,
    page_gate,
    page_problems,
    validate_server_side,
    write_vendor_payloads,
)
from .split import PdfPart, extract_pages, page_count, positional_pdf, split_pdf

logger = logging.getLogger(__name__)

DEFAULT_INCREMENTAL_CHAIN: tuple[str, ...] = ("ovisocr3", "mineru-vlm", "paddleocr-vl-1.6", "manual")
OVIS = "ovisocr3"
MINERU = "mineru-vlm"
PADDLE = "paddleocr-vl-1.6"
MANUAL = "manual"
PADDLE_MAX_PAGES_PER_PART = 200

#: statuses of a whole engine run; only ``ok`` / ``partial`` carry usable pages
ENGINE_STATUSES = ("ok", "partial", "auth_failed", "unavailable", "cost_refused", "error", "timeout")
PAGE_STATUSES = ("ok", "failed", "needs_review")

__all__ = [
    "DEFAULT_INCREMENTAL_CHAIN",
    "ChainResult",
    "ChainStopped",
    "CloudEngine",
    "CloudResult",
    "CloudTransport",
    "EngineResult",
    "ManualEngine",
    "ModalConfig",
    "ModalOvisEngine",
    "OcrEngine",
    "PageOutcome",
    "PdfPart",
    "SubstituteEngine",
    "build_document",
    "extract_pages",
    "gate_pages",
    "load_incremental_chain",
    "mineru_engine",
    "paddle_engine",
    "route_by_size",
    "run_chain",
    "split_pdf",
    "validate_server_side",
    "write_vendor_payloads",
]


# ---------------------------------------------------------------------- data types


@dataclass(frozen=True)
class PageOutcome:
    book_page: int
    engine: str
    status: str
    record: dict | None
    vendor_payload: dict | None
    audit: dict
    notice: str | None


@dataclass
class EngineResult:
    engine: str
    status: str
    pages: dict[int, PageOutcome]
    failed_pages: list[int]
    notice: str | None
    error: str | None
    archive: dict[str, dict]
    #: spend ledger refs of the paid output in this result; the caller hands them to
    #: ``mark_saved`` of the engine once it has durably stored what it keeps
    spend_refs: tuple[str, ...] = ()


@dataclass
class ChainResult:
    pages: dict[int, PageOutcome]
    archive: dict[str, dict]
    alerts: list[str]
    notices: list[str]
    manual_pages: list[int]
    engine_calls: list[str]
    engine_versions: dict[str, str] = field(default_factory=dict)
    #: ``spend_refs`` of every engine result the chain used (see :class:`EngineResult`)
    spend_refs: list[str] = field(default_factory=list)

    @staticmethod
    def is_all_fallback(meta: Mapping[str, Any] | None) -> bool:
        """True when ``meta`` (``meta.json`` or ``ocr_pages.json``) has only ``manual`` fallback pages."""
        if not isinstance(meta, Mapping) or not meta:
            return False
        pages = meta.get("pages")
        if isinstance(pages, list) and pages:
            return all(
                isinstance(p, Mapping) and p.get("engine") == MANUAL and not p.get("elements")
                for p in pages
            )
        engines = meta.get("page_engines")
        count = meta.get("page_count")
        gaps = meta.get("gap_pages")
        if isinstance(engines, (list, tuple, set)) and engines:
            if any(str(e) != MANUAL for e in engines):
                return False
            if isinstance(count, int) and count > 0 and isinstance(gaps, (list, tuple, set)):
                return len(gaps) >= count
            return True
        if isinstance(count, int) and count > 0 and isinstance(gaps, (list, tuple, set)):
            return len(gaps) >= count
        return False


@dataclass(frozen=True)
class ModalConfig:
    max_usd: float = 0.5
    max_usd_worst: float = 1.0
    max_pages_per_call: int = 60
    max_containers: int = 2
    timeout_s: int = 1500
    #: wall-clock bound of one invocation = min(max_timeout_s, timeout_s + per_page_s x pages)
    per_page_s: float = 0.0
    max_timeout_s: int | None = None
    #: per-call override sent as ``timeout_s`` to ``POST /v1/jobs`` when set; otherwise ``timeout_s``
    per_call_timeout_s: int | None = None
    service_url: str | None = None
    token: str | None = None
    poll_s: float = 2.0

    def wall_timeout_s(self, pages: int) -> float:
        wall = float(self.timeout_s) + float(self.per_page_s) * max(0, int(pages))
        if self.max_timeout_s is not None:
            wall = min(wall, float(self.max_timeout_s))
        return wall


class OcrEngine(Protocol):
    name: str

    def run(self, pdf_path: Path, page_map: list[int], out_dir: Path) -> EngineResult: ...


class CloudTransport(Protocol):
    def convert(self, pdf_path: Path, *, token: str, engine: str) -> CloudResult: ...


def vendor_relpath(book_page: int, engine: str) -> str:
    return f"raw/vendor/p{int(book_page):04d}.{engine}.json"


def _failed_result(name: str, status: str, page_map: Sequence[int], *, notice=None, error=None) -> EngineResult:
    return EngineResult(
        engine=name, status=status, pages={}, failed_pages=list(page_map), notice=notice,
        error=error, archive={},
    )


# ---------------------------------------------------------------------- configuration


def load_incremental_chain() -> tuple[str, ...]:
    """``ocr_chain`` of ``ocr_engines.json``; missing or invalid -> the incremental default."""
    from deeptutor.services.rag.tm_blocks.engine_config import OcrEngineSettings

    path = OcrEngineSettings.default_path()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_INCREMENTAL_CHAIN
    if not isinstance(data, dict) or "ocr_chain" not in data:
        return DEFAULT_INCREMENTAL_CHAIN
    chain = data["ocr_chain"]
    if not isinstance(chain, list) or not chain or not all(isinstance(n, str) for n in chain):
        return DEFAULT_INCREMENTAL_CHAIN
    try:
        OcrEngineSettings.validate_chain(chain)
    except ValueError:
        return DEFAULT_INCREMENTAL_CHAIN
    return tuple(OcrEngineSettings.load(Path(path)).ocr_chain)


# ---------------------------------------------------------------------- manual


class ManualEngine:
    """Last link: every open page becomes an empty ``manual`` page in state ``needs_review``."""

    name = MANUAL

    def run(self, pdf_path: Path, page_map: list[int], out_dir: Path) -> EngineResult:
        pages = {
            int(book): PageOutcome(
                book_page=int(book),
                engine=MANUAL,
                status="needs_review",
                record={"page_index": int(book), "source": "ocr", "engine": MANUAL, "elements": []},
                vendor_payload=None,
                audit={},
                notice=None,
            )
            for book in page_map
        }
        return EngineResult(
            engine=MANUAL, status="ok", pages=pages, failed_pages=[], notice=None, error=None, archive={},
        )


class SubstituteEngine:
    """An engine that runs only when ``after`` ended with one of ``on`` (a ``substitutes`` rule)."""

    def __init__(self, inner: Any, *, after: str, on: Sequence[str]) -> None:
        self.inner = inner
        self.name = inner.name
        self.after = after
        self.on = frozenset(on)

    def run_if(self, statuses: Mapping[str, str]) -> bool:
        return statuses.get(self.after) in self.on

    def run(self, pdf_path: Path, page_map: list[int], out_dir: Path) -> EngineResult:
        return self.inner.run(pdf_path, page_map, out_dir)


def route_by_size(engines: Sequence[Any], pages: int, small_max_pages: int) -> list[Any]:
    """The configured engines in the order they are tried for ``pages`` pages.

    Up to ``small_max_pages`` the cloud engines come first, in their configured order, and OvisOCR3
    is the last resort. A cloud engine that otherwise only replaces another one then follows after
    any failure: waiting for the GPU costs the student more than a second cloud call.
    """
    if pages > small_max_pages:
        return list(engines)
    direct = [e.inner if isinstance(e, SubstituteEngine) else e for e in engines]
    cloud = [e for e in direct if e.name in (MINERU, PADDLE)]
    others = [e for e in direct if e.name not in (MINERU, PADDLE)]
    return cloud + others if cloud else list(engines)


# ---------------------------------------------------------------------- cloud


class CloudEngine:
    """MinerU / Paddle through a :class:`CloudTransport` (real one: ``cloud_http``)."""

    def __init__(
        self,
        name: str,
        token_env: str,
        transport: CloudTransport,
        max_pages_per_part: int | None,
        *,
        credentials: Any = None,
        ledger: Any = None,
        stop: Callable[[], bool] | None = None,
    ) -> None:
        self.name = name
        self.token_env = token_env
        self.transport = transport
        self.max_pages_per_part = max_pages_per_part
        self.credentials = credentials
        self.ledger = ledger
        self.stop = stop

    def _record(self, pages: int, status: str, error: str | None = None) -> None:
        """Every cloud call is recorded too (pages, engine, status, error; cost unknown here)."""
        if self.ledger is None:
            return
        try:
            self.ledger.record(
                {"engine": self.name, "run_id": None, "pages": pages, "estimate_usd": None,
                 "actual_usd": None, "status": status, "error": error}
            )
        except Exception:
            logger.exception("could not record the %s call", self.name)

    def _blocked(self) -> str | None:
        """Notice when the registry says not to call (expired / needs replacement)."""
        if self.credentials is None or self.token_env not in CREDENTIAL_NAMES:
            return None
        try:
            status = self.credentials.status(self.token_env)
        except Exception as exc:  # an unreadable registry must not stop the chain
            logger.warning("credential registry unreadable for %s: %s", self.token_env, type(exc).__name__)
            return None
        state = status.get("state")
        if state == "expired":
            return f"{self.name} 密钥已过期（{self.token_env}，有效期 {status.get('expiry')}），未调用；请更换密钥"
        if state == "needs_replacement":
            return f"{self.name} 密钥需更换（{self.token_env}，此前鉴权失败），未调用；请更换密钥后标记已更换"
        if state == "expiring":
            logger.warning(
                "%s: credential %s expires in %s day(s) (%s)",
                self.name, self.token_env, status.get("days_left"), status.get("expiry"),
            )
        return None

    def run(self, pdf_path: Path, page_map: list[int], out_dir: Path) -> EngineResult:
        page_map = [int(p) for p in page_map]
        from .credentials import OcrSecretStore

        token = OcrSecretStore.resolve_default(self.token_env)
        if not token.strip():
            return _failed_result(
                self.name, "unavailable", page_map,
                notice=f"{self.name} 不可用：密钥 {self.token_env} 未配置（设置或环境变量）",
                error="unavailable",
            )
        blocked = self._blocked()
        if blocked is not None:
            return _failed_result(self.name, "unavailable", page_map, notice=blocked, error="unavailable")
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        source = positional_pdf(Path(pdf_path), page_map, out_dir, "input")
        if self.max_pages_per_part and len(page_map) > self.max_pages_per_part:
            parts = split_pdf(source, out_dir / "parts", self.max_pages_per_part)
        else:
            parts = [PdfPart(path=source, page_map=tuple(range(len(page_map))))]
        pages: dict[int, PageOutcome] = {}
        archive: dict[str, dict] = {}
        errors: list[str] = []
        for part in parts:
            books = [page_map[k] for k in part.page_map]
            if self.stop is not None and self.stop():
                errors.append("stopped")
                break
            try:
                result = self.transport.convert(part.path, token=token, engine=self.name)
            except Exception as exc:  # the message may quote request details: sanitize it
                detail = CloudError.describe(exc)
                errors.append(detail)
                self._record(len(books), "error", detail)
                continue
            detail = CloudError.sanitize(result.error) if result.error else None
            self._record(len(books), str(result.status), detail)
            if result.status == "auth_failed":
                if self.credentials is not None and self.token_env in CREDENTIAL_NAMES:
                    try:
                        self.credentials.record_auth_failure(self.token_env)
                    except Exception as exc:
                        logger.warning("could not record auth failure of %s: %s", self.token_env, type(exc).__name__)
                notice = f"{self.name} 鉴权失败（{self.token_env}），改走下一引擎；请更换密钥"
                logger.warning(notice)
                return EngineResult(
                    engine=self.name, status="auth_failed", pages={},
                    failed_pages=list(page_map), notice=notice, error="auth_failed", archive=archive,
                )
            if result.status != "ok" or not result.pages:
                errors.append(detail or str(result.status))
                continue
            for job_page, record, payload in result.pages:
                job_page = int(job_page)
                if not 0 <= job_page < len(books):
                    continue
                book = books[job_page]
                rel = vendor_relpath(book, self.name)
                rec = copy.deepcopy(record)
                rec["page_index"] = book
                rec["engine"] = self.name
                rec["vendor_raw"] = rel
                rec.setdefault("source", "ocr")
                archive[rel] = copy.deepcopy(payload)
                pages[book] = PageOutcome(
                    book_page=book, engine=self.name, status="ok", record=rec,
                    vendor_payload=copy.deepcopy(payload), audit={}, notice=None,
                )
        failed = [b for b in page_map if b not in pages]
        if not pages:
            status = "unavailable" if errors and all(e == "unavailable" for e in errors) else "error"
            return EngineResult(
                engine=self.name, status=status, pages={}, failed_pages=list(page_map), notice=None,
                error=CloudError.sanitize(",".join(sorted(set(errors))) or "error"), archive=archive,
            )
        return EngineResult(
            engine=self.name, status="partial" if failed else "ok", pages=pages, failed_pages=failed,
            notice=None, error=CloudError.sanitize(",".join(sorted(set(errors)))) or None, archive=archive,
        )


def mineru_engine(transport: CloudTransport, credentials: Any = None, *, ledger: Any = None,
                  stop: Callable[[], bool] | None = None) -> CloudEngine:
    return CloudEngine(MINERU, "MINERU_API_KEY", transport, None, credentials=credentials, ledger=ledger, stop=stop)


def paddle_engine(transport: CloudTransport, credentials: Any = None, *, ledger: Any = None,
                  stop: Callable[[], bool] | None = None) -> CloudEngine:
    return CloudEngine(
        PADDLE, "PADDLE_OCR_TOKEN", transport, PADDLE_MAX_PAGES_PER_PART,
        credentials=credentials, ledger=ledger, stop=stop,
    )


# ---------------------------------------------------------------------- Modal / ocr_serving


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class _Invocation:
    status: str  # ok / partial / cost_refused / budget_exhausted / auth_failed / error / timeout / stopped
    exit_code: int | None
    run_id: str | None
    error: str | None
    spawned: bool = True
    can_bisect: bool = False
    estimate_usd: float | None = None
    actual_usd: float | None = None
    books: dict[str, dict[str, Any]] = field(default_factory=dict)
    needs_reconcile: bool = False
    client_job_id: str | None = None
    #: reconcile reasons of the transport (``cost``, ``results``)
    reconcile: tuple[str, ...] = ()
    #: ``entry_id`` of its spend ledger row
    spend_ref: str | None = None


#: bound on the page bisection of ONE refused part, in units of max_usd_worst; no batch cap
BATCH_WORST_FACTOR = 2.0


class OvisBookMapper:
    """Maps an ``ocr_serving_batch`` v1 book (from HTTP or disk) to ``PageOutcome`` objects."""

    @staticmethod
    def map_book(
        doc: Any,
        status: Any,
        vendor_by_page: Mapping[int, dict[str, Any]],
        books: Sequence[int],
        source_label: str = "http",
    ) -> tuple[dict[int, PageOutcome], dict[str, dict], str | None]:
        pages: dict[int, PageOutcome] = {}
        archive: dict[str, dict] = {}
        if not isinstance(doc, dict) or not isinstance(status, dict):
            return pages, archive, None
        version = doc["engine_version"] if isinstance(doc.get("engine_version"), str) else None
        raw_failed = status.get("failed_page_indexes")
        if not isinstance(raw_failed, list) or any(
            not isinstance(i, int) or isinstance(i, bool) for i in raw_failed
        ):
            logger.warning(
                "ocr book %s: status has no valid failed_page_indexes list; treating the book as unreadable",
                source_label,
            )
            return pages, archive, None
        failed = set(raw_failed)
        records = {
            r.get("page_index"): r for r in (doc.get("pages") or []) if isinstance(r, dict)
        }
        for local, book in enumerate(books):
            record = records.get(local)
            if record is None:
                continue
            raw_payload = vendor_by_page.get(local)
            payload = copy.deepcopy(raw_payload) if isinstance(raw_payload, dict) else None
            rec = copy.deepcopy(record)
            rec["page_index"] = int(book)
            rec["engine"] = rec.get("engine") or OVIS
            if payload is not None:
                rel = vendor_relpath(book, OVIS)
                rec["vendor_raw"] = rel
                archive[rel] = payload
            else:
                rec.pop("vendor_raw", None)
            ok = local not in failed and payload is not None and rec.get("engine") == OVIS
            pages[int(book)] = PageOutcome(
                book_page=int(book), engine=OVIS, status="ok" if ok else "failed", record=rec,
                vendor_payload=payload, audit={}, notice=None,
            )
        return pages, archive, version

    @staticmethod
    def map_batch_book(
        book_obj: Any, books: Sequence[int]
    ) -> tuple[dict[int, PageOutcome], dict[str, dict], str | None]:
        if not isinstance(book_obj, dict):
            return {}, {}, None
        vendor_by_page: dict[int, dict[str, Any]] = {}
        for item in book_obj.get("vendor_raw") or []:
            if isinstance(item, dict) and isinstance(item.get("page_index"), int) and isinstance(item.get("payload"), dict):
                vendor_by_page[int(item["page_index"])] = item["payload"]
        return OvisBookMapper.map_book(
            book_obj.get("ocr_pages"),
            book_obj.get("status"),
            vendor_by_page,
            books,
            str(book_obj.get("sha256") or "http"),
        )


def read_ocr_book(
    book_dir: Path, books: Sequence[int]
) -> tuple[dict[int, PageOutcome], dict[str, dict], str | None]:
    """One ``ocr_serving`` book directory (``ocr_pages.json``, ``status.json``, ``raw/vendor/``)
    as page outcomes: local page ``k`` becomes book page ``books[k]``.  Also returns the archive
    (book-page vendor paths) and the document's ``engine_version`` (``None`` when absent).
    Shared by the adoption of left-over paid books (``adopt.py``)."""
    book_dir = Path(book_dir)
    try:
        doc = json.loads((book_dir / "ocr_pages.json").read_text(encoding="utf-8"))
        status = json.loads((book_dir / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}, {}, None
    vendor_by_page: dict[int, dict[str, Any]] = {}
    for local in range(len(books)):
        vendor_file = book_dir / vendor_relpath(local, OVIS)
        try:
            payload = json.loads(vendor_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict):
            vendor_by_page[local] = payload
    return OvisBookMapper.map_book(doc, status, vendor_by_page, books, str(book_dir))


def gate_pages(result: EngineResult) -> tuple[EngineResult, dict[int, list[str]]]:
    """Run the per-page server-side gate (``merge.page_problems``) on an engine's usable pages.

    A safety net for every engine (Modal and cloud): a page whose
    record fails is demoted to ``failed`` (and added to ``failed_pages``), so ``run_chain`` hands only that
    page to the next engine instead of the whole source failing in ``_store``.  Pages that pass are kept
    as they are; the result's ``status`` is unchanged.  Returns the (possibly new) result and the problems
    of each demoted page."""
    if result is None or result.status not in ("ok", "partial") or not result.pages:
        return result, {}
    failed = set(result.failed_pages or [])
    gate = page_gate()
    pages = dict(result.pages)
    demoted: dict[int, list[str]] = {}
    for book, outcome in result.pages.items():
        if book in failed or outcome.status != "ok" or outcome.engine == MANUAL:
            continue
        problems = page_problems(outcome.record, gate=gate)
        if problems:
            demoted[book] = problems
            pages[book] = replace(outcome, status="failed")
    if not demoted:
        return result, {}
    return replace(result, pages=pages, failed_pages=sorted(failed | set(demoted))), demoted


def is_complete_result(result: EngineResult, page_map: Sequence[int]) -> bool:
    """Every page of ``page_map`` read: status ``ok``, no failed page, every page passes the per-page
    gate (a result to publish now)."""
    if result is None or result.status != "ok" or result.failed_pages:
        return False
    if not all(b in result.pages and result.pages[b].status == "ok" for b in page_map):
        return False
    return not gate_pages(result)[1]


def _accepts(fn: Callable[..., Any], name: str) -> bool:
    """``fn`` names the keyword ``name`` (a ``**kwargs`` wrapper may forward it nowhere)."""
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


def accepts_on_result(run_many: Callable[..., Any]) -> bool:
    """``run_many`` takes the ``on_result`` keyword or ``**kwargs``."""
    try:
        params = inspect.signature(run_many).parameters
    except (TypeError, ValueError):
        return False
    return "on_result" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


class ModalOvisEngine:
    """OvisOCR3 on Modal via the Gradus OCR HTTP job API (``/v1/jobs``)."""

    name = OVIS
    token_env = "GRADUS_OCR_TOKEN"
    url_env = "GRADUS_OCR_URL"

    def __init__(
        self,
        config: ModalConfig,
        *,
        ledger: Any = None,
        stop: Callable[[], bool] | None = None,
        transport: Any = None,
    ) -> None:
        self.config = config
        self.ledger = ledger
        self.stop = stop
        self.transport = transport
        self.last_engine_version: str | None = None
        #: invocations actually started (a paid call may have run)
        self.spawned = 0
        #: ledger entry_id -> refs (one per source) not yet reported saved
        self._unsaved: dict[str, set[str]] = {}

    def _resolve_credentials(self) -> tuple[str, str] | None:
        url = (self.config.service_url or os.environ.get(self.url_env) or "").strip()
        token = (self.config.token or os.environ.get(self.token_env) or "").strip()
        if self.transport is not None:
            return (url or "http://transport", token or "transport-token")
        missing = [name for name, val in ((self.url_env, url), (self.token_env, token)) if not val]
        if missing:
            logger.warning(
                "ocr_incremental: %s unavailable: %s not configured; falling back to next engine",
                OVIS,
                ", ".join(missing),
            )
            return None
        return url, token

    def _get_transport(self, url: str, pages: int) -> Any:
        if self.transport is not None:
            return self.transport
        from .cloud_http import OvisHttpTransport

        return OvisHttpTransport(
            base_url=url,
            poll_s=self.config.poll_s,
            timeout_s=self.config.wall_timeout_s(pages),
            stop=self.stop,
        )

    def _open_entry(self, pages: int, parts: int) -> tuple[str, str]:
        """Write this invocation's own ledger row durably BEFORE the create POST.

        The row (``status: submitted``, reasons ``cost`` and ``results``, a fresh
        ``client_job_id``) is later updated only by its ``entry_id``, when the ``job_id``
        arrives and when the call ends.  After a crash it stays flagged; no later invocation
        reads, reuses or clears it.  Raises when the row cannot be written (no paid call
        without a durable record).  Returns ``(entry_id, client_job_id)``."""
        entry_id, client_job_id = uuid.uuid4().hex, uuid.uuid4().hex
        if self.ledger is not None:
            self.ledger.upsert(
                entry_id,
                {
                    "engine": OVIS,
                    "client_job_id": client_job_id,
                    "run_id": client_job_id,
                    "pages": pages,
                    "parts": parts,
                    "estimate_usd": None,
                    "actual_usd": None,
                    "status": "submitted",
                    "exit_code": None,
                    "needs_reconcile": True,
                    "reconcile": ["cost", "results"],
                },
            )
        return entry_id, client_job_id

    def _invoke(
        self, pdfs: Sequence[Path], shas: Sequence[str], pages: int, url: str, token: str
    ) -> _Invocation:
        cfg = self.config
        call_timeout = int(cfg.per_call_timeout_s if cfg.per_call_timeout_s is not None else cfg.timeout_s)
        try:
            entry_id, client_job_id = self._open_entry(pages, len(shas))
        except Exception as exc:  # noqa: BLE001 - no durable record: do not start a paid job
            logger.exception("ocr_incremental: %s not started: spend ledger not writable", OVIS)
            return _Invocation(
                "error", None, None, "spend ledger not writable: " + CloudError.describe(exc),
                spawned=False,
            )

        def on_job_id(job_id: str) -> None:
            if self.ledger is not None:
                self.ledger.upsert(entry_id, {"job_id": job_id, "run_id": job_id})

        inv = self._invoke_job(
            pdfs, shas, pages, url, token, call_timeout, client_job_id, on_job_id
        )
        inv.spend_ref = entry_id
        return inv

    def _invoke_job(
        self,
        pdfs: Sequence[Path],
        shas: Sequence[str],
        pages: int,
        url: str,
        token: str,
        call_timeout: int,
        client_job_id: str,
        on_job_id: Callable[[str], None],
    ) -> _Invocation:
        cfg = self.config
        transport = self._get_transport(url, pages)
        payloads = [(sha, Path(path).read_bytes()) for sha, path in zip(shas, pdfs)]
        self.spawned += 1
        extra: dict[str, Any] = {}
        if _accepts(transport.run_job, "client_job_id"):
            extra["client_job_id"] = client_job_id
        if _accepts(transport.run_job, "on_job_id"):
            extra["on_job_id"] = on_job_id
        try:
            res = transport.run_job(
                payloads,
                token=token,
                max_usd=cfg.max_usd,
                max_usd_worst=cfg.max_usd_worst,
                max_pages_per_call=cfg.max_pages_per_call,
                max_containers=cfg.max_containers,
                timeout_s=call_timeout,
                wall_timeout_s=cfg.wall_timeout_s(pages),
                **extra,
            )
        except Exception as exc:  # noqa: BLE001 - sanitize unexpected transport error
            # run_job never raises; if a transport does, a paid job may exist: flag it
            return _Invocation(
                "error",
                None,
                None,
                CloudError.describe(exc),
                spawned=True,
                needs_reconcile=True,
                reconcile=("cost", "results"),
            )

        # one place carries the job identity and reconcile state, whatever the outcome
        client_job_id = getattr(res, "client_job_id", None)
        reasons = tuple(getattr(res, "reconcile", ()) or ())
        if not reasons and getattr(res, "needs_reconcile", False):
            reasons = ("cost", "results")
        common: dict[str, Any] = {
            "exit_code": None,
            "run_id": res.job_id or client_job_id,
            "estimate_usd": res.estimate_usd,
            "actual_usd": None if "cost" in reasons else res.actual_usd,
            "needs_reconcile": bool(reasons),
            "client_job_id": client_job_id,
            "reconcile": reasons,
        }
        if res.status == "cost_refused":
            logger.warning(
                "ocr_incremental: cost_refused (422): pdfs=%d, pages=%d, max_usd=%s, max_usd_worst=%s",
                len(pdfs),
                pages,
                cfg.max_usd,
                cfg.max_usd_worst,
            )
            return _Invocation(
                "cost_refused",
                error=res.error or "cost_refused",
                spawned=True,
                can_bisect=bool(res.can_bisect),
                **common,
            )
        if res.status == "budget_exhausted":
            logger.warning(
                "ocr_incremental: budget_exhausted (422): pdfs=%d, pages=%d",
                len(pdfs),
                pages,
            )
            return _Invocation(
                "cost_refused",
                error="budget_exhausted",
                spawned=bool(reasons),
                can_bisect=False,
                **common,
            )
        return _Invocation(
            status=res.status,
            error=res.error,
            spawned=True,
            can_bisect=False,
            books=dict(res.books or {}),
            **common,
        )

    def _record_spend(
        self, inv: _Invocation, pages: int, parts: int, users: Sequence[int] = ()
    ) -> None:
        """One ledger row per invocation, whatever its outcome; unknown costs are null.

        ``needs_reconcile`` with its ``reconcile`` reasons: ``cost`` and ``results`` from the
        transport, and ``unsaved`` while books it read are only in memory.  ``unsaved`` is
        dropped (``SpendLedger.resolve``) once the caller called :meth:`mark_saved` for every
        source in ``users`` (indexes of the ``run_many`` sources that use its books)."""
        inv.spend_ref = inv.spend_ref or uuid.uuid4().hex
        reasons = list(inv.reconcile)
        if inv.books:
            reasons.append("unsaved")
            self._unsaved[inv.spend_ref] = {f"{inv.spend_ref}#{i}" for i in users}
        if self.ledger is None:
            return
        try:
            row: dict[str, Any] = {
                "engine": OVIS,
                "entry_id": inv.spend_ref,
                "run_id": inv.run_id,
                "pages": pages,
                "parts": parts,
                "estimate_usd": inv.estimate_usd,
                "actual_usd": inv.actual_usd,
                "status": inv.status,
                "exit_code": inv.exit_code,
            }
            if inv.client_job_id:
                row["client_job_id"] = inv.client_job_id
            drop: tuple[str, ...] = ()
            if reasons:
                row["needs_reconcile"] = True
                row["reconcile"] = reasons
            else:
                drop = ("needs_reconcile", "reconcile")
            # completes the row written before the call (or appends one); status leaves "submitted"
            self.ledger.upsert(inv.spend_ref, row, drop=drop)
        except Exception:
            logger.exception("could not record %s spend for job %s", OVIS, inv.run_id)

    def mark_saved(self, refs: Sequence[str]) -> None:
        """The caller durably stored what it keeps of the results carrying ``refs``; a ledger
        row whose sources are all saved loses its ``unsaved`` reason.  Never raises."""
        for ref in refs:
            entry_id = str(ref).split("#", 1)[0]
            waiting = self._unsaved.get(entry_id)
            if waiting is None:
                continue
            waiting.discard(str(ref))
            if waiting:
                continue
            del self._unsaved[entry_id]
            if self.ledger is None:
                continue
            try:
                self.ledger.resolve(entry_id, "unsaved")
            except Exception:
                logger.exception("could not mark %s spend entry %s saved", OVIS, entry_id)

    def _read_http_book(
        self, book_obj: Any, books: Sequence[int]
    ) -> tuple[dict[int, PageOutcome], dict[str, dict]]:
        pages, archive, version = OvisBookMapper.map_batch_book(book_obj, books)
        if version is not None:
            self.last_engine_version = version
        return pages, archive

    # -- public --------------------------------------------------------------------

    def run(self, pdf_path: Path, page_map: list[int], out_dir: Path) -> EngineResult:
        return self.run_many([(Path(pdf_path), list(page_map))], out_dir)[0]

    def run_many(
        self,
        sources: Sequence[tuple[Path, list[int]]],
        out_dir: Path,
        on_result: Callable[[int, EngineResult], None] | None = None,
    ) -> list[EngineResult]:
        """All part PDFs of all sources in one HTTP job (container reuse)."""
        creds = self._resolve_credentials()
        if creds is None:
            notice = f"{OVIS} unavailable: {self.url_env} or {self.token_env} not configured"
            return [
                _failed_result(OVIS, "unavailable", [int(p) for p in pm], notice=notice, error="unavailable")
                for _, pm in sources
            ]
        url, token = creds
        out_dir = Path(out_dir)
        created = not out_dir.exists()
        out_dir.mkdir(parents=True, exist_ok=True)
        parts_dir = out_dir.parent / f".{out_dir.name}.parts-{uuid.uuid4().hex[:8]}"
        parts_dir.mkdir(parents=True)
        try:
            unique: dict[str, Path] = {}
            assignments: list[list[tuple[str, list[int]]]] = []
            maps: list[list[int]] = []
            for index, (pdf_path, page_map) in enumerate(sources):
                page_map = [int(p) for p in page_map]
                maps.append(page_map)
                source = positional_pdf(Path(pdf_path), page_map, parts_dir, f"src{index:03d}")
                rows: list[tuple[str, list[int]]] = []
                for part in split_pdf(source, parts_dir / f"s{index:03d}", self.config.max_pages_per_call):
                    sha = _sha256_file(part.path)
                    unique.setdefault(sha, part.path)
                    rows.append((sha, [page_map[k] for k in part.page_map]))
                assignments.append(rows)
            part_pages = {sha: 0 for sha in unique}
            for rows in assignments:
                for sha, books in rows:
                    part_pages[sha] = len(books)
            # part sha -> [(unit sha, local page indexes of the part, invocation)]
            outcome: dict[str, list[tuple[str, list[int], _Invocation]]] = {}
            notified: set[int] = set()

            def notify() -> None:
                if on_result is None:
                    return
                for i, rows in enumerate(assignments):
                    if i in notified or not all(sha in outcome for sha, _books in rows):
                        continue
                    notified.add(i)
                    result = self._result(rows, maps[i], outcome, i)
                    if not is_complete_result(result, maps[i]):
                        continue
                    try:
                        on_result(i, result)
                    except Exception:  # noqa: BLE001 - publishing is the caller's; the run goes on
                        logger.exception("ocr_incremental: on_result callback failed for source %d", i)

            def users_of(part_shas: Sequence[str]) -> list[int]:
                wanted = set(part_shas)
                return [i for i, rows in enumerate(assignments) if any(s in wanted for s, _ in rows)]

            groups: list[list[str]] = [list(unique)] if unique else []
            while groups:
                group = groups.pop(0)
                if self.stop is not None and self.stop():
                    inv = _Invocation("stopped", None, None, "stopped", spawned=False)
                else:
                    pages = sum(part_pages[s] for s in group)
                    inv = self._invoke([unique[s] for s in group], group, pages, url, token)
                    self._record_spend(inv, pages, len(group), users_of(group))
                if inv.status == "cost_refused" and inv.can_bisect:
                    if len(group) > 1:
                        half = len(group) // 2
                        groups[:0] = [group[:half], group[half:]]
                        continue
                    sha = group[0]
                    outcome[sha] = self._bisect_part(
                        unique[sha], part_pages[sha], parts_dir, url, token, users_of([sha])
                    )
                    notify()
                    continue
                for sha in group:
                    outcome[sha] = [(sha, list(range(part_pages[sha])), inv)]
                notify()
            if created and not any(out_dir.iterdir()):
                out_dir.rmdir()  # nothing ran (cost refusal): leave no directory behind
            return [self._result(rows, maps[i], outcome, i) for i, rows in enumerate(assignments)]
        finally:
            shutil.rmtree(parts_dir, ignore_errors=True)

    def _bisect_part(
        self,
        part: Path,
        count: int,
        parts_dir: Path,
        url: str,
        token: str,
        users: Sequence[int] = (),
    ) -> list[tuple[str, list[int], _Invocation]]:
        """Bisect one refused part by pages within its own ``2 x max_usd_worst`` budget."""
        worst = float(self.config.max_usd_worst)
        budget = BATCH_WORST_FACTOR * worst
        spent = 0.0
        units: list[tuple[str, list[int], _Invocation]] = []
        refused = _Invocation("cost_refused", None, None, "cost_refused", spawned=False)
        chunks: list[list[int]] = []
        if count > 1:
            half = count // 2
            chunks = [list(range(half)), list(range(half, count))]
        else:
            units.append(("", list(range(count)), refused))
        while chunks:
            chunk = chunks.pop(0)
            if self.stop is not None and self.stop():
                units.append(("", chunk, _Invocation("stopped", None, None, "stopped", spawned=False)))
                continue
            if spent + worst > budget + 1e-9:
                units.append(
                    (
                        "",
                        chunk,
                        _Invocation(
                            "cost_refused",
                            None,
                            None,
                            f"bisection budget of this part used ({BATCH_WORST_FACTOR:g} x max_usd_worst)",
                            spawned=False,
                        ),
                    )
                )
                continue
            sub = extract_pages(part, chunk, parts_dir / f"sub-{uuid.uuid4().hex[:8]}.pdf").path
            sub_sha = _sha256_file(sub)
            inv = self._invoke([sub], [sub_sha], len(chunk), url, token)
            self._record_spend(inv, len(chunk), 1, users)
            if inv.status == "cost_refused" and inv.can_bisect:
                if len(chunk) > 1:
                    half = len(chunk) // 2
                    chunks[:0] = [chunk[:half], chunk[half:]]
                else:
                    units.append(("", chunk, inv))
                continue
            if inv.spawned:
                spent += worst  # it ran: count the guard's own upper bound
            units.append((sub_sha, chunk, inv))
        return units

    def _result(
        self,
        rows: list[tuple[str, list[int]]],
        page_map: list[int],
        outcome: Mapping[str, list[tuple[str, list[int], _Invocation]]],
        index: int = 0,
    ) -> EngineResult:
        pages: dict[int, PageOutcome] = {}
        archive: dict[str, dict] = {}
        bad: list[_Invocation] = []
        refs: list[str] = []
        for sha, books in rows:
            for unit, local, inv in outcome[sha]:
                ref = f"{inv.spend_ref}#{index}"
                if inv.spend_ref and inv.books and ref not in refs:
                    refs.append(ref)
                got: dict[int, PageOutcome] = {}
                if unit and unit in inv.books:
                    got, arch = self._read_http_book(inv.books[unit], [books[k] for k in local])
                    pages.update(got)
                    archive.update(arch)
                if not got and inv.status not in ("ok", "partial"):
                    bad.append(inv)
        failed = [b for b in page_map if b not in pages or pages[b].status != "ok"]
        if not pages and bad:
            first = bad[0]
            return EngineResult(
                engine=OVIS, status=first.status, pages={}, failed_pages=list(page_map),
                notice=None, error=first.error, archive={}, spend_refs=tuple(refs),
            )
        notice = None
        if bad:
            kinds = sorted({b.status for b in bad})
            notice = f"{OVIS}: some parts did not run ({', '.join(kinds)}); their pages go to the next engine"
        if not pages and not bad:
            return EngineResult(
                engine=OVIS, status="error", pages={}, failed_pages=list(page_map), notice=None,
                error="no result for this PDF", archive={}, spend_refs=tuple(refs),
            )
        return EngineResult(
            engine=OVIS, status="partial" if failed else "ok", pages=pages, failed_pages=failed,
            notice=notice, error=None, archive=archive, spend_refs=tuple(refs),
        )


OvisHttpEngine = ModalOvisEngine


# ---------------------------------------------------------------------- chain


def _source_index(pdf_path: Path, page_map: list[int]) -> tuple[dict[int, int], bool, int]:
    count = page_count(pdf_path)
    positional = count == len(page_map)
    return ({book: (k if positional else book) for k, book in enumerate(page_map)}, positional, count)


class ChainStopped(Exception):
    """The stop flag was set (server shutdown): no further engine is started."""


def run_chain(
    engines: Sequence[Any],
    pdf_path: Path,
    page_map: list[int],
    work_dir: Path,
    *,
    precomputed: Mapping[int, EngineResult] | None = None,
    stop: Callable[[], bool] | None = None,
) -> ChainResult:
    """Run the chain over ``page_map`` (book pages of ``pdf_path``).

    ``precomputed`` maps an engine index to a result obtained elsewhere (the batch runner's
    shared Modal invocation for the first engine); that engine is not called again.
    ``stop`` is checked before each engine and after the last one: once set, the chain raises
    :class:`ChainStopped` instead of handing pages on (a shutdown never falls back to a paid
    cloud engine).
    """
    pdf_path = Path(pdf_path)
    page_map = [int(p) for p in page_map]
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    src_index, positional, count = _source_index(pdf_path, page_map)
    identity = positional or page_map == list(range(count))
    pending = list(page_map)
    final: dict[int, PageOutcome] = {}
    history: dict[int, list[tuple[str, dict | None]]] = {}
    archive: dict[str, dict] = {}
    alerts: list[str] = []
    notices: list[str] = []
    calls: list[str] = []
    statuses: dict[str, str] = {}
    versions: dict[str, str] = {}
    spend_refs: list[str] = []
    for index, engine in enumerate(engines):
        if not pending:
            break
        if stop is not None and stop():
            raise ChainStopped("stopped before " + str(getattr(engine, "name", "?")))
        name = str(getattr(engine, "name", type(engine).__name__))
        gate = getattr(engine, "run_if", None)
        if callable(gate) and not gate(statuses):
            continue
        if precomputed is not None and index in precomputed:
            result = precomputed[index]
        else:
            if pending == page_map and identity:
                source = pdf_path
            else:
                source = extract_pages(
                    pdf_path, [src_index[b] for b in pending], work_dir / f"{index:02d}-{name}.input.pdf"
                ).path
            try:
                result = engine.run(source, list(pending), work_dir / f"{index:02d}-{name}")
            except Exception as exc:  # an engine bug must not lose the pages
                logger.exception("OCR engine %s failed", name)
                result = _failed_result(name, "error", pending, error=type(exc).__name__)
        spend_refs.extend(r for r in getattr(result, "spend_refs", ()) or () if r not in spend_refs)
        # Per-page server-side gate; a failing page goes on to the next engine
        result, demoted = gate_pages(result)
        for book in sorted(demoted):
            if book in pending:
                codes = ",".join(sorted({p.split("@", 1)[0] for p in demoted[book]}))
                alerts.append(f"page_gate: {name} page {book} failed the server-side page checks ({codes}); "
                              "the page falls back to the next engine")
        calls.append(name)
        statuses[name] = result.status
        version = getattr(engine, "last_engine_version", None)
        if isinstance(version, str) and version:
            versions[name] = version
        archive.update(result.archive or {})
        notice = result.notice
        if result.status == "auth_failed" and not notice:
            token_env = getattr(engine, "token_env", None) or "?"
            notice = f"{name} 鉴权失败（{token_env}），改走下一引擎；请更换密钥"
        if notice:
            notices.append(notice)
        if result.status == "cost_refused":
            alerts.append(f"cost_refused: {name} refused the run (ocr_serving exit 3); pages fall back to the next engine")
        elif result.status == "timeout":
            alerts.append(f"timeout: {name} did not finish in time; pages fall back to the next engine")
        elif result.status in ("error", "unavailable"):
            detail = CloudError.sanitize(result.error or result.status)
            alerts.append(f"{result.status}: {name} failed ({detail}); pages fall back to the next engine")
            logger.warning(
                "ocr_incremental: %s error: %s; pages fall back to the next engine", name, detail
            )
        usable = result.status in ("ok", "partial")
        failed_set = set(result.failed_pages or [])
        still: list[int] = []
        for book in pending:
            outcome = result.pages.get(book) if usable else None
            if outcome is not None and book not in failed_set and outcome.status in ("ok", "needs_review"):
                final[book] = outcome
                continue
            still.append(book)
            payload = None
            if outcome is not None:
                payload = outcome.vendor_payload
                if payload is None and isinstance(outcome.record, dict):
                    payload = archive.get(str(outcome.record.get("vendor_raw") or ""))
            history.setdefault(book, []).append((name, payload))
        pending = still
    if stop is not None and stop():
        raise ChainStopped("stopped")  # an engine may have been cut short: do not keep its result
    if pending:  # no manual link at the end: the open pages still become needs_review gaps
        leftover = ManualEngine().run(pdf_path, pending, work_dir)
        final.update(leftover.pages)
    for book, outcome in list(final.items()):
        tried = history.get(book) or []
        if outcome.engine == OVIS or not tried:
            continue
        audit: dict[str, Any] = {"retries": len(tried), "repair_method": f"rerun_fallback:{outcome.engine}"}
        previous = [payload for _, payload in tried if payload is not None]
        if previous:
            audit["replaced_text_sha256"] = canonical_sha256(previous[-1])
        record = copy.deepcopy(outcome.record) if isinstance(outcome.record, dict) else None
        if record is not None:
            record["audit"] = {**(record.get("audit") or {}), **audit}
        final[book] = replace(outcome, record=record, audit=audit)
    manual_pages = sorted(b for b, o in final.items() if o.engine == MANUAL or o.status == "needs_review")
    return ChainResult(
        pages=dict(sorted(final.items())), archive=archive, alerts=alerts, notices=notices,
        manual_pages=manual_pages, engine_calls=calls, engine_versions=versions,
        spend_refs=spend_refs,
    )
