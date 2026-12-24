"""Production wiring of the incremental OCR runner.

Settings file: ``<settings_dir>/ocr_incremental.json`` (``DEEPTUTOR_OCR_INCREMENTAL_FILE``
overrides it).  No secrets: Modal credentials are read by the Modal client itself, cloud
tokens by name from the environment at call time.

```json
{
  "version": 1,
  "modal": {
    "python": "/abs/ocr_serving/.venv/bin/python",
    "ocr_serving_repo": "/abs/ocr_serving",
    "pythonpath": [],
    "max_usd": 0.5, "max_usd_worst": 1.0,
    "max_pages_per_call": 60, "max_containers": 2,
    "timeout_s": 1500, "per_page_s": 2.0, "max_timeout_s": 7200, "per_call_timeout_s": null
  },
  "model_revision": "<OvisOCR3 weights revision>",
  "kb_plan_path": null,
  "adopt_dirs": [],
  "small_file_max_pages": 60,
  "bib": {"enabled": true, "lookup_cache": null, "max_attempts": 5,
          "backoff_s": [60, 300, 1800, 7200, 43200], "max_per_round": 20, "overrides": null}
}
```

``adopt_dirs`` (optional): complete paid ``ocr_serving`` books found under these
directories are adopted into the runner's OCR cache at start-up (``adopt.adopt_books``).

``small_file_max_pages`` (optional): files with at most this many pages go to the cloud
engines first and skip the batching wait; 0 gives every file the configured order. The queue and
its runner read it at start-up, attachments at every recognition.

``bib`` is optional: ``lookup_cache`` null means the workspace's
``PathService.get_book_meta_lookup_db()``; ``enabled: false`` switches the bibliographic
record off (no write, no request).

``pythonpath`` defaults to empty: ``ocr_serving`` carries its own pipeline
and validators and imports nothing from DT (the subprocess still gets ``ocr_serving_repo``).  The
engine chain is ``ocr_engines.json``'s ``ocr_chain`` (``load_incremental_chain``); a
``substitutes`` rule whose engine is not in the chain is inserted after its source and runs
only on the listed statuses.  Without a settings file, or when the chain names
``ovisocr3`` without a ``modal`` section, no runner is installed (uploads fail with the
"not configured" message instead of silently going to a paid cloud engine).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any, Callable, ClassVar, Sequence

from .engines import (
    MANUAL,
    MINERU,
    OVIS,
    PADDLE,
    ManualEngine,
    ModalConfig,
    ModalOvisEngine,
    SubstituteEngine,
    load_incremental_chain,
    mineru_engine,
    paddle_engine,
)
from .scripts_path import repo_root

logger = logging.getLogger(__name__)

ENV_FILE = "DEEPTUTOR_OCR_INCREMENTAL_FILE"
FILE_NAME = "ocr_incremental.json"
DEFAULT_MODAL = {
    "max_usd": 0.5,
    "max_usd_worst": 1.0,
    "max_pages_per_call": 60,
    "max_containers": 2,
    # wall clock of one invocation: timeout_s + per_page_s x pages, at most max_timeout_s
    "timeout_s": 1500,
    "per_page_s": 2.0,
    "max_timeout_s": 7200,
    "per_call_timeout_s": None,
}
#: OvisOCR3 needs about 270 s before the first page, then 0.42 s per page.
DEFAULT_SMALL_FILE_MAX_PAGES = 60
ENGINE_VERSIONS = {MINERU: "mineru-v4-vlm", PADDLE: "PaddleOCR-VL-1.6", MANUAL: MANUAL}


@dataclass(frozen=True)
class IncrementalSettings:
    modal: ModalConfig | None
    model_revision: str
    kb_plan_path: Path | None
    ocr_serving_commit: str | None
    #: directories whose complete paid books are adopted at start-up (``adopt.py``)
    adopt_dirs: tuple[str, ...] = ()
    #: up to this many pages the cloud engines come first (``engines.route_by_size``)
    small_file_max_pages: int = DEFAULT_SMALL_FILE_MAX_PAGES


def settings_path() -> Path:
    override = os.environ.get(ENV_FILE)
    if override:
        return Path(override)
    from deeptutor.services.config.runtime_settings import _global_settings_dir

    return _global_settings_dir() / FILE_NAME


def load_settings(path: Path | None = None) -> IncrementalSettings | None:
    """``None`` when the file is absent; ``ValueError`` when it is invalid."""
    target = Path(path) if path is not None else settings_path()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{target} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{target} must hold an object")
    modal = None
    raw = data.get("modal")
    if raw is not None:
        if not isinstance(raw, dict):
            raise ValueError("modal must be an object")
        values = {**DEFAULT_MODAL, **{k: raw[k] for k in DEFAULT_MODAL if k in raw}}
        service_url = (
            str(raw["url"]).strip()
            if isinstance(raw.get("url"), str) and raw["url"].strip()
            else None
        )
        modal = ModalConfig(
            max_usd=float(values["max_usd"]),
            max_usd_worst=float(values["max_usd_worst"]),
            max_pages_per_call=int(values["max_pages_per_call"]),
            max_containers=int(values["max_containers"]),
            timeout_s=int(values["timeout_s"]),
            per_page_s=float(values["per_page_s"]),
            max_timeout_s=int(values["max_timeout_s"]) if values["max_timeout_s"] is not None else None,
            per_call_timeout_s=(
                int(values["per_call_timeout_s"]) if values["per_call_timeout_s"] is not None else None
            ),
            service_url=service_url,
        )
        if modal.max_pages_per_call <= 0 or modal.timeout_s <= 0:
            raise ValueError("modal max_pages_per_call and timeout_s must be positive")
    plan = data.get("kb_plan_path")
    adopt = data.get("adopt_dirs")
    if adopt is None:
        adopt = []
    if not isinstance(adopt, list) or not all(isinstance(d, str) and d for d in adopt):
        raise ValueError("adopt_dirs must be a list of directory paths")
    small = data.get("small_file_max_pages", DEFAULT_SMALL_FILE_MAX_PAGES)
    if not isinstance(small, int) or isinstance(small, bool) or small < 0:
        raise ValueError("small_file_max_pages must be a whole number of pages, 0 or more")
    return IncrementalSettings(
        modal=modal,
        model_revision=str(data.get("model_revision") or "unknown"),
        kb_plan_path=Path(plan) if plan else None,
        ocr_serving_commit=str(data["ocr_serving_commit"]) if data.get("ocr_serving_commit") else None,
        adopt_dirs=tuple(adopt),
        small_file_max_pages=small,
    )


def small_file_max_pages() -> int:
    """The setting for the queue, which also takes uploads while the settings are unusable."""
    try:
        settings = load_settings()
    except ValueError:
        settings = None
    return settings.small_file_max_pages if settings else DEFAULT_SMALL_FILE_MAX_PAGES


# ------------------------------------------------------------------ bib

_bib_caches: dict[str, Any] = {}
_bib_caches_lock = threading.Lock()


def load_bib_settings(path: Path | None = None) -> Any:
    """``bib`` section of the settings file; defaults when the file or the section is absent.
    ``ValueError`` when the file or the section is invalid."""
    from .bib import BibSettings

    target = Path(path) if path is not None else settings_path()
    if not target.is_file():
        return BibSettings()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{target} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{target} must hold an object")
    return BibSettings.from_dict(data.get("bib"))


class EngineCatalog:
    """Engine order and availability for the admin settings page.

    ``available`` is false when the engine cannot run with the current configuration:
    MinerU/Paddle need a key (stored in ``ocr_secrets.json`` or the environment) and no
    ``expired`` / ``needs_replacement`` state; OvisOCR3 needs the ``modal`` section of
    ``ocr_incremental.json``; ``manual`` is always available.  ``credential_state`` carries
    the expiry state when a key exists.  This mirrors :meth:`CloudEngine._blocked`: a missing
    key, an ``expired`` key and a ``needs_replacement`` key all make the engine unavailable
    with a reason; an ``expiring`` key stays available.
    """

    ENGINE_CREDENTIALS: ClassVar[dict[str, str]] = {
        MINERU: "MINERU_API_KEY",
        PADDLE: "PADDLE_OCR_TOKEN",
    }

    @classmethod
    def snapshot(cls) -> dict[str, Any]:
        from deeptutor.services.ocr_incremental import service
        from deeptutor.services.rag.tm_blocks.engine_config import OcrEngineSettings
        from deeptutor.services.rag.tm_blocks.page_elements import MANUAL_ENGINE, VENDOR_ENGINES

        from .credentials import OcrSecretStore

        chain = list(OcrEngineSettings.load().ocr_chain)
        store = OcrSecretStore.default()
        sources = store.sources()
        try:
            statuses = {row["name"]: row for row in service.get_credential_registry().status_all()}
        except Exception as exc:  # noqa: BLE001 - an unreadable registry must not break the page
            logger.warning("ocr_incremental: credential registry unreadable: %s", type(exc).__name__)
            statuses = {}
        modal_ready, modal_reason = cls._modal_state()
        names = [
            *(name for name in chain if name != MANUAL_ENGINE),
            *(name for name in sorted(VENDOR_ENGINES) if name not in chain),
            MANUAL_ENGINE,
        ]
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for name in names:
            if name in seen:
                continue
            seen.add(name)
            if name == MANUAL_ENGINE:
                rows.append(
                    {
                        "name": name,
                        "available": True,
                        "reason": None,
                        "credential": None,
                        "credential_state": None,
                    }
                )
                continue
            if name == OVIS:
                rows.append(
                    {
                        "name": name,
                        "available": modal_ready,
                        "reason": modal_reason,
                        "credential": None,
                        "credential_state": None,
                    }
                )
                continue
            credential = cls.ENGINE_CREDENTIALS.get(name)
            if credential is None:
                rows.append(
                    {
                        "name": name,
                        "available": False,
                        "reason": "unknown engine",
                        "credential": None,
                        "credential_state": None,
                    }
                )
                continue
            state = (
                "missing"
                if sources.get(credential) == "missing"
                else str((statuses.get(credential) or {}).get("state") or "ok")
            )
            if state == "missing":
                available, reason = False, (
                    f"{credential} is not configured in the settings store or the environment"
                )
            elif state == "needs_replacement":
                available, reason = False, (
                    f"{credential} needs replacement after an authentication failure"
                )
            elif state == "expired":
                expiry = (statuses.get(credential) or {}).get("expiry")
                available, reason = False, (
                    f"{credential} expired on {expiry}; set a new key and expiry"
                )
            else:
                available, reason = True, None
            rows.append(
                {
                    "name": name,
                    "available": available,
                    "reason": reason,
                    "credential": credential,
                    "credential_state": state,
                }
            )
        return {
            "ocr_chain": chain,
            "effective_chain": list(OcrEngineSettings.effective_chain()),
            "engines": rows,
        }

    @classmethod
    def structural_reasons(cls, chain: Sequence[str]) -> dict[str, str]:
        """Engines in *chain* this deployment cannot build at all, whatever its credentials.

        Today that is only ``ovisocr3`` without the ``modal`` section of
        ``ocr_incremental.json``: the runner would fail to build the engine list.  A missing,
        expired or replaced key is a credential state, not structural -- the admin may store the
        chain first and fix the key afterwards -- so it is not reported here.
        """
        reasons: dict[str, str] = {}
        if OVIS in chain:
            ready, reason = cls._modal_state()
            if not ready:
                reasons[OVIS] = reason or "ocr_incremental.json has no modal section"
        return reasons

    @classmethod
    def _modal_state(cls) -> tuple[bool, str | None]:
        """Whether ``ocr_incremental.json`` carries the Modal section ``ovisocr3`` needs."""
        try:
            settings = load_settings()
        except Exception as exc:  # noqa: BLE001 - the admin page reports the reason instead of failing
            logger.warning("ocr_incremental: settings could not be read: %s", type(exc).__name__)
            return False, "ocr_incremental.json could not be read"
        if settings is None:
            return False, "ocr_incremental.json is missing"
        if settings.modal is None:
            return False, "ocr_incremental.json has no modal section"
        return True, None


def bib_index(state_dir: Path) -> Any:
    from .bib import INDEX_FILE, PendingBibIndex

    return PendingBibIndex(Path(state_dir) / INDEX_FILE)


def _workspace_cache(settings: Any, job: Any) -> Any:
    """The persistent lookup cache of the workspace that owns the job (opened once per file)."""
    from deeptutor.services.path_service import get_path_service
    from deeptutor.services.rag.book_meta_lookup import LookupCache

    path = Path(settings.lookup_cache) if settings.lookup_cache else get_path_service().get_book_meta_lookup_db()
    key = str(path)
    with _bib_caches_lock:
        cache = _bib_caches.get(key)
        if cache is None:
            cache = _bib_caches[key] = LookupCache(path)
        return cache


def close_bib_caches() -> None:
    """Close the workspace lookup caches opened so far (shutdown)."""
    with _bib_caches_lock:
        caches = list(_bib_caches.values())
        _bib_caches.clear()
    for cache in caches:
        try:
            cache.close()
        except Exception:  # noqa: BLE001
            logger.debug("closing a bib lookup cache failed", exc_info=True)


def _validate_entry(job: Any) -> None:
    """A retry rebuilds its job from the pending index file: a user workspace key must match the
    digest of the ``kb_base`` it names (as ``resolve_queue_scope`` makes it); ``kb_id`` and
    ``raw_name`` were already checked when the job was rebuilt."""
    import hashlib

    from .bib import BadEntry

    key = job.kb_key or ""
    if key.startswith("u/"):
        digest = hashlib.sha256(str(job.kb_base).encode("utf-8")).hexdigest()[:8]
        if key.split("/", 3)[2] != digest:
            raise BadEntry("workspace key does not match kb_base")


def make_bib_lookup(settings: Any, *, ol: Any = None, cr: Any = None) -> Any:
    """``BibLookup`` for production: per-workspace cache, work done as the record's owner."""
    from .bib import BibLookup
    from .steps import job_context

    return BibLookup(
        cache=None,
        ol=ol,
        cr=cr,
        cache_for=lambda job: _workspace_cache(settings, job),
        scope=job_context,
        validate=_validate_entry,
    )


def build_bib_step(state_dir: Path, settings: Any) -> Callable[[Any], None]:
    """The ingest step (offline: the lookup cache is read, the network is never used).  With
    ``enabled: false`` it writes nothing, but still clears a replaced document's carried bib."""
    from .bib import make_write_bib_step
    from .clock import SystemClock

    return make_write_bib_step(
        make_bib_lookup(settings), clock=SystemClock(), index=bib_index(state_dir), settings=settings
    )


BIB_ROUND_BUDGET_S = 30.0
BIB_CLIENT_TIMEOUT_S = 10.0


def _bounded(client: Any) -> Any:
    """A retry round must stay short: a low request timeout (``max_retries=1`` is set on creation)."""
    import httpx

    client._http.timeout = httpx.Timeout(BIB_CLIENT_TIMEOUT_S)
    return client


def run_bib_retries(
    state_dir: Path,
    *,
    clock: Any = None,
    settings: Any = None,
    stop: Callable[[], bool] | None = None,
    budget_s: float | None = BIB_ROUND_BUDGET_S,
) -> list[str]:
    """One retry round (service timer): the only caller that builds network clients.

    Does nothing (no client, no request) while the pending index is empty or disabled.  The round
    is bounded: the per-round entry cap, ``budget_s`` of wall time, ``stop()`` between entries,
    10 s request timeout and one retry per request."""
    from deeptutor.services.rag.book_meta_lookup import CrossrefClient, OpenLibraryClient

    from .bib import retry_pending
    from .clock import SystemClock

    settings = settings if settings is not None else load_bib_settings()
    index = bib_index(state_dir)
    if not settings.enabled or not index.entries():
        return []
    with _bounded(OpenLibraryClient(max_retries=1)) as ol, _bounded(CrossrefClient(max_retries=1)) as cr:
        lookup = make_bib_lookup(settings, ol=ol, cr=cr)  # a fresh breaker every round
        return retry_pending(
            index, lookup=lookup, clock=clock or SystemClock(), settings=settings, stop=stop, budget_s=budget_s
        )


def git_head(repo: Path) -> str | None:
    """Commit of a checkout read from its ``.git`` files (no subprocess)."""
    git = Path(repo) / ".git"
    try:
        if git.is_file():
            pointer = git.read_text(encoding="utf-8").strip()
            if not pointer.startswith("gitdir:"):
                return None
            git = (Path(repo) / pointer.split(":", 1)[1].strip()).resolve()
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head or None
        ref = head.split(":", 1)[1].strip()
        common = git
        commondir = git / "commondir"
        if commondir.is_file():
            common = (git / commondir.read_text(encoding="utf-8").strip()).resolve()
        for base in (git, common):
            target = base / ref
            if target.is_file():
                return target.read_text(encoding="utf-8").strip() or None
        packed = common / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1] == ref:
                    return parts[0]
    except OSError:
        return None
    return None


def build_engines(
    chain: tuple[str, ...],
    settings: IncrementalSettings,
    *,
    ledger: Any,
    credentials: Any,
    stop: Callable[[], bool] | None,
) -> list[Any]:
    from deeptutor.services.rag.tm_blocks.engine_config import OcrEngineSettings

    from .cloud_http import MinerUHttpTransport, PaddleHttpTransport

    def make(name: str) -> Any:
        if name == OVIS:
            if settings.modal is None:
                raise ValueError("ocr_chain names ovisocr3 but ocr_incremental.json has no modal section")
            return ModalOvisEngine(settings.modal, ledger=ledger, stop=stop)
        if name == MINERU:
            return mineru_engine(MinerUHttpTransport(stop=stop), credentials=credentials, ledger=ledger, stop=stop)
        if name == PADDLE:
            return paddle_engine(PaddleHttpTransport(stop=stop), credentials=credentials, ledger=ledger, stop=stop)
        if name == MANUAL:
            return ManualEngine()
        raise ValueError(f"unknown OCR engine {name!r}")

    engines: list[Any] = []
    substitutes = OcrEngineSettings.load().substitutes
    for name, rule in OcrEngineSettings._chain_steps(chain, substitutes):
        engines.append(make(name))
        if rule is not None:
            engines.append(SubstituteEngine(make(rule["use"]), after=name, on=rule.get("on") or ()))
    engines.append(ManualEngine())  # Open pages always end as needs_review gaps
    return engines


def build_production_runner(
    state_dir: Path,
    *,
    review: Any,
    ledger: Any,
    credentials: Any,
    stop: Callable[[], bool] | None = None,
    cancelled: Callable[[str], bool] | None = None,
) -> tuple[Any | None, str]:
    """``(runner, message)``; ``runner`` is ``None`` when the incremental OCR is not configured."""
    from .discipline_label import DisciplineLabeler
    from .runner import IncrementalBatchRunner
    from .steps import ProductionSteps

    try:
        settings = load_settings()
    except ValueError as exc:
        return None, f"ocr_incremental.json is invalid: {exc}"
    if settings is None:
        return None, f"no {FILE_NAME}; incremental OCR runner not installed"
    try:
        bib_settings = load_bib_settings()
    except ValueError as exc:
        return None, f"ocr_incremental.json bib section is invalid: {exc}"
    chain = load_incremental_chain()
    try:
        engines = build_engines(chain, settings, ledger=ledger, credentials=credentials, stop=stop)
    except ValueError as exc:
        return None, str(exc)

    def reload_engines() -> list[Any]:
        """The chain ``ocr_engines.json`` holds now (read when a batch starts, not before)."""
        return build_engines(
            load_incremental_chain(), settings, ledger=ledger, credentials=credentials, stop=stop
        )

    dt_commit = git_head(repo_root()) or "unknown"
    serving_commit = settings.ocr_serving_commit or "unknown"

    def upstream(meta: dict) -> dict:
        versions = dict(meta.get("engine_versions") or {})
        names = list(meta.get("page_engines") or meta.get("engine_calls") or [])
        return {
            "dt_commit": dt_commit,
            "ocr_serving_commit": serving_commit,
            "model_revision": settings.model_revision,
            "engines": {n: versions.get(n) or ENGINE_VERSIONS.get(n, n) for n in names},
        }

    def engine_version() -> str:
        from .scripts_path import ensure_scripts_importable

        ensure_scripts_importable()
        from scripts import import_ocr_cache

        return import_ocr_cache._engine_signature("ovisocr")[1]

    def cache_signature() -> str:
        """The active parse-cache signature: the one ``import_cache`` imports under."""
        from .scripts_path import ensure_scripts_importable

        ensure_scripts_importable()
        from scripts import import_ocr_cache

        return import_ocr_cache._engine_signature("ovisocr")[0]

    try:
        from deeptutor.multi_user.paths import get_admin_path_service

        parse_cache_root: Path | None = get_admin_path_service().get_parse_cache_root()
    except Exception:  # noqa: BLE001 - no pass 0b(b) then; OCR results still import as before
        logger.exception("ocr_incremental: could not resolve the parse cache root; pass 0b(b) is off")
        parse_cache_root = None

    runner = IncrementalBatchRunner(
        engines,
        kb_base=Path(state_dir) / "unused-kb-base",
        work_root=Path(state_dir) / "work",
        steps=ProductionSteps(
            plan_path=settings.kb_plan_path, bib_step=build_bib_step(Path(state_dir), bib_settings)
        ).step_set(),
        review=review,
        engine_version=engine_version,
        upstream=upstream,
        stop=stop,
        cancelled=cancelled,
        parse_cache_root=parse_cache_root,
        cache_signature=cache_signature,
        engines_reload=reload_engines,
        discipline_labeler=DisciplineLabeler.build(),
        small_max_pages=settings.small_file_max_pages,
    )
    runner.adopt_dirs = tuple(settings.adopt_dirs)
    return runner, f"incremental OCR runner installed (chain {', '.join(chain)})"
