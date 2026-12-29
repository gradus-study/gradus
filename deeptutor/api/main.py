# Modified by the Gradus project, 2026.
import asyncio
from collections.abc import Sequence
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import sys

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from deeptutor.logging import configure_logging
from deeptutor.modules.catalog import module_enabled
from deeptutor.services.config import (
    ensure_runtime_settings_files,
    export_runtime_settings_to_env,
    load_system_settings,
)
from deeptutor.services.config.origins import allowed_browser_origins
from deeptutor.services.public_errors import new_reference, public_message

ensure_runtime_settings_files()
export_runtime_settings_to_env(overwrite=True)
configure_logging()
logger = logging.getLogger(__name__)


class _SuppressWsNoise(logging.Filter):
    """Suppress noisy uvicorn logs for WebSocket connection churn."""

    _SUPPRESSED = ("connection open", "connection closed")

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(f in msg for f in self._SUPPRESSED)


logging.getLogger("uvicorn.error").addFilter(_SuppressWsNoise())

CONFIG_DRIFT_ERROR_TEMPLATE = (
    "Configuration Drift Detected: Capability tool references {drift} are not "
    "registered in the runtime tool registry. Register the missing tools or "
    "remove the stale tool names from the capability manifests."
)
RETIRED_CHAT_ENGINE_VARIABLE = "DEEPTUTOR_CHAT_ENGINE"


def _reject_retired_chat_engine_setting() -> None:
    """Refuse to start when the environment still asks for the deleted chat engine.

    Only the Python loop exists now, so ``python`` (the old default) is harmless.
    Any other value used to pick an engine that is gone; starting anyway would
    silently ignore what the operator asked for.
    """
    value = os.environ.get(RETIRED_CHAT_ENGINE_VARIABLE)
    if value is not None and value.strip().lower() != "python":
        raise RuntimeError(
            f"{RETIRED_CHAT_ENGINE_VARIABLE}={value!r} is retired: only the Python chat loop "
            "remains. Remove the variable from the environment."
        )


def validate_tool_consistency():
    """
    Validate that capability manifests only reference tools that are actually
    registered in the runtime ``ToolRegistry``.
    """
    try:
        from deeptutor.runtime.registry.capability_registry import get_capability_registry
        from deeptutor.runtime.registry.tool_registry import get_tool_registry

        capability_registry = get_capability_registry()
        tool_registry = get_tool_registry()
        from deeptutor.tools.builtin_specs import BUILTIN_TOOL_NAMES

        available_tools = set(tool_registry.list_tools()) | set(BUILTIN_TOOL_NAMES)

        referenced_tools = set()
        for manifest in capability_registry.get_manifests():
            referenced_tools.update(manifest.get("tools_used", []) or [])

        drift = referenced_tools - available_tools
        if drift:
            raise RuntimeError(CONFIG_DRIFT_ERROR_TEMPLATE.format(drift=drift))
    except RuntimeError:
        logger.exception("Configuration validation failed")
        raise
    except Exception:
        logger.exception("Failed to load configuration for validation")
        raise


def _build_cors_settings() -> dict[str, object]:
    """Build CORS settings for both localhost and remote Docker deployments."""
    return {
        "allow_origins": allowed_browser_origins(load_system_settings()),
        "allow_origin_regex": None,
        "mode": "explicit",
    }


def _forget_scheduled_jobs(user_id: str, _places: Sequence[Path]) -> int:
    from deeptutor.services.cron import CronOwner, get_cron_service

    # Not through the service: this runs in a thread, and it wakes the event loop. The scheduler
    # notices the change before it runs the next job.
    owner = CronOwner(kind="chat", user_id=user_id)
    return get_cron_service().repository.delete_owner(owner.key)


def _forget_recognition_records(_user_id: str, places: Sequence[Path]) -> int:
    from deeptutor.services.ocr_incremental.service import forget_libraries_gone_from

    return forget_libraries_gone_from(places)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from deeptutor.runtime.isolated_worker import (
        remove_abandoned_directories,
        remove_abandoned_directories_later,
    )
    from deeptutor.runtime.loop_lag_watchdog import LoopLagWatchdog
    from deeptutor.utils import pdf_backend

    watchdog = LoopLagWatchdog(asyncio.get_running_loop())
    app.state.loop_lag_watchdog = watchdog
    watchdog.start()
    # Copies of students' files that a killed process could not delete.
    await asyncio.to_thread(remove_abandoned_directories)
    second_cleanup = asyncio.create_task(remove_abandoned_directories_later())
    try:
        async with _application_lifespan(app):
            yield
    finally:
        second_cleanup.cancel()
        await asyncio.to_thread(pdf_backend.shutdown)
        await asyncio.to_thread(watchdog.stop)


@asynccontextmanager
async def _application_lifespan(app: FastAPI):
    """
    Application lifecycle management
    Gracefully handle startup and shutdown events, avoid CancelledError
    """
    _reject_retired_chat_engine_setting()
    # Execute on startup
    logger.info("Application startup")
    app.state.ready = False

    # Validate configuration consistency
    from deeptutor.plugins.registry import system_plugin_context

    with system_plugin_context():
        validate_tool_consistency()

    # The move vocabulary comes from the vendored tutor schema; log an error now if it is unreadable.
    # Intentionally skipped when the mastery module is disabled, since move_vocab is mastery-owned.
    if module_enabled("mastery"):
        from deeptutor.learning.move_vocab import MoveVocabulary

        MoveVocabulary.self_check()

    # Build one process-level dependency graph.  Every adapter resolves turns
    # through this container, so a WebSocket cannot accidentally construct a
    # second store/runtime for the same authenticated scope.
    from deeptutor.app.container import get_application_container

    application_container = getattr(app.state, "application_container", None)
    if application_container is None:
        with system_plugin_context():
            application_container = get_application_container()
        app.state.application_container = application_container
    await application_container.start()
    if module_enabled("knowledge"):
        from deeptutor.api.utils.progress_broadcaster import ProgressBroadcaster
        from deeptutor.api.utils.task_log_stream import get_task_stream_manager
        from deeptutor.knowledge.progress_events import install_progress_ports

        install_progress_ports(
            broadcast=ProgressBroadcaster.get_instance().broadcast,
            emit_task_event=get_task_stream_manager().emit,
        )
        from deeptutor.api.routers.knowledge import library_copy_ports
        from deeptutor.services.rag import install_library_ports

        install_library_ports(library_copy_ports())
        from deeptutor.access.account import AccountEvent, subscribe
        from deeptutor.services.kb_catalog.reading import forget_account

        subscribe(AccountEvent.deleted, forget_account)
    migration_reports = await application_container.run_startup_data_migrations()
    legacy_reports = migration_reports["legacy_chat"]
    migrated_reports = [report for report in legacy_reports if report.get("source_hash")]
    if migrated_reports:
        logger.info(
            "Legacy chat migration complete: imported=%s skipped=%s archived=%s",
            sum(int(report.get("imported") or 0) for report in migrated_reports),
            sum(int(report.get("skipped") or 0) for report in migrated_reports),
            [report.get("archived_to", "") for report in migrated_reports],
        )
    workspace_migrated = sum(
        int(report.get("migrated") or 0) for report in migration_reports["workspace_preferences"]
    )
    if workspace_migrated:
        logger.info(
            "Workspace session migration complete: migrated=%s scopes=%s",
            workspace_migrated,
            len(migration_reports["workspace_preferences"]),
        )

    try:
        if module_enabled("mastery"):
            from deeptutor.access.account import account_context, registered_users
            from deeptutor.learning.assessment import reconcile_linked_assessments

            recovered = failed = 0
            for user in registered_users():
                with account_context(user.id):
                    user_recovered, user_failed = await reconcile_linked_assessments()
                recovered += user_recovered
                failed += user_failed
            if recovered or failed:
                logger.info("Linked assessment recovery: recovered=%s failed=%s", recovered, failed)
    except Exception:
        logger.exception("Failed to reconcile linked assessments at startup")

    # Initialize LLM client early so OPENAI_* env vars are available before
    # any downstream provider integrations start.
    try:
        from deeptutor.multi_user.paths import get_admin_path_service
        from deeptutor.services.config.model_catalog import ModelCatalogService
        from deeptutor.services.config.provider_runtime import resolve_llm_runtime_config
        from deeptutor.services.llm import get_llm_client
        from deeptutor.services.llm.config import LLMConfig

        catalog_service = ModelCatalogService.get_instance(
            get_admin_path_service().get_settings_file("model_catalog")
        )
        resolved = resolve_llm_runtime_config(
            catalog=catalog_service.load(), service=catalog_service
        )
        llm_client = get_llm_client(
            LLMConfig(
                model=resolved.model,
                api_key=resolved.api_key,
                base_url=resolved.base_url,
                effective_url=resolved.effective_url,
                binding=resolved.binding,
                provider_name=resolved.provider_name,
                provider_mode=resolved.provider_mode,
                api_version=resolved.api_version,
                extra_headers=resolved.extra_headers,
                wire_api=resolved.wire_api,
                api_format=resolved.api_format,
                reasoning_effort=resolved.reasoning_effort,
                context_window=resolved.context_window,
            )
        )
        logger.info(f"LLM client initialized: model={llm_client.config.model}")
    except Exception as e:
        logger.warning(f"Failed to initialize LLM client at startup: {e}")

    from deeptutor.runtime.coordination import BackgroundCommandKind

    async def _handle_background_command(command) -> None:
        kind = str(command.kind)
        if kind == BackgroundCommandKind.CRON_RELOAD:
            from deeptutor.modules.catalog import require_module

            require_module("calendar")
            from deeptutor.services.cron import get_cron_service

            get_cron_service().reload()
            return

        raise ValueError(f"Unknown background command kind: {kind}")

    cron_service = None
    try:
        if module_enabled("calendar"):
            from deeptutor.services.cron import get_cron_service

            cron_service = get_cron_service()
            loop = asyncio.get_running_loop()

            def _notify_cron_change() -> None:
                task = loop.create_task(
                    application_container.coordinator.submit_background_command(
                        BackgroundCommandKind.CRON_RELOAD
                    )
                )
                task.add_done_callback(
                    lambda completed: completed.exception() if not completed.cancelled() else None
                )

            cron_service.change_notifier = _notify_cron_change
    except Exception:
        logger.exception("Failed to configure cron change notifications")

    # Every process owns a catalog scheduler so an ingest in
    # that process pre-builds its book. Only the background leader owns the
    # startup sweep.
    catalog_prebuild = None
    try:
        if module_enabled("knowledge"):
            from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild

            catalog_prebuild = BookCatalogPrebuild.start(app)
    except Exception as e:
        logger.warning(f"Book catalog prebuild failed to start: {e}")

    opening_indexes = None
    if module_enabled("knowledge"):
        from deeptutor.services.rag.opening_index import OpeningIndexes

        opening_indexes = OpeningIndexes.of(app)
        opening_indexes.listen()

    # The first search of a library need not wait for its dense index; nothing waits for this.
    dense_preload = None
    if module_enabled("knowledge"):
        try:
            from deeptutor.access.knowledge import admin_kb_base_dir
            from deeptutor.services.rag.hybrid import preload

            dense_preload = preload.start(admin_kb_base_dir())
        except Exception as e:
            logger.warning(f"Dense index preload failed to start: {e}")

    from deeptutor.modules.services import module_service_callbacks
    from deeptutor.runtime.background_leader import BackgroundLeaderSupervisor

    start_callbacks = list(module_service_callbacks("start", application_container))
    stop_callbacks = list(module_service_callbacks("stop", application_container))
    from deeptutor.access.account_reconciliation import AccountReconciliation

    account_reconciliation = AccountReconciliation()
    start_callbacks.append(account_reconciliation.start)
    stop_callbacks.append(account_reconciliation.stop)
    from deeptutor.multi_user.deleted_accounts import DeletedAccountCleanup

    # Whether or not the module is on: it may have been when the data was made.
    deleted_account_cleanup = DeletedAccountCleanup(
        (_forget_scheduled_jobs, _forget_recognition_records)
    )
    start_callbacks.append(deleted_account_cleanup.start)
    stop_callbacks.append(deleted_account_cleanup.stop)
    if catalog_prebuild is not None:
        start_callbacks.append(catalog_prebuild.start_leader_sweep)
        stop_callbacks.append(catalog_prebuild.stop_leader_sweep)
    if opening_indexes is not None:
        start_callbacks.append(opening_indexes.start_sweep)
        stop_callbacks.append(opening_indexes.stop_sweep)

    background_supervisor = BackgroundLeaderSupervisor(
        application_container.coordinator,
        application_container.worker_id,
        start_callbacks=start_callbacks,
        stop_callbacks=stop_callbacks,
        recovery_callback=application_container.recover_once,
        control_callback=_handle_background_command,
        renew_interval_seconds=application_container.settings.renew_interval_seconds,
        recovery_interval_seconds=application_container.settings.recovery_interval_seconds,
    )
    app.state.background_supervisor = background_supervisor
    await background_supervisor.start()

    # Incremental OCR queue ticker (system context, application-level state
    # dir). Only the worker holding the leader lock dispatches; it also recovers rows
    # left running by a previous process, so no new upload is needed after a restart.
    ocr_ticker_started = False
    try:
        if module_enabled("knowledge"):
            from deeptutor.services.ocr_incremental import service as ocr_incremental_service

            # Engine chain + ingest runner from ocr_incremental.json (the
            # placeholder stays when it is absent), credential expiry check.
            try:
                ocr_incremental_service.install_default_runner()
            except Exception as e:
                logger.warning(f"Incremental OCR runner not installed: {e}")
            ocr_incremental_service.ensure_ticker()
            ocr_ticker_started = True
            ocr_incremental_service.ensure_credentials_timer()
    except Exception as e:
        logger.warning(f"Incremental OCR ticker failed to start: {e}")

    app.state.ready = True
    yield

    # Execute on shutdown
    app.state.ready = False
    logger.info("Application shutdown")

    if catalog_prebuild is not None:
        try:
            await catalog_prebuild.stop()
        except Exception as e:
            logger.warning(f"Book catalog prebuild failed to stop: {e}")
    if opening_indexes is not None:
        await opening_indexes.stop()
    if dense_preload is not None:
        await dense_preload.stop()

    if ocr_ticker_started:
        try:
            await ocr_incremental_service.stop_ticker()
            await ocr_incremental_service.stop_credentials_timer()
        except Exception as e:
            logger.warning(f"Incremental OCR ticker failed to stop: {e}")

    if module_enabled("knowledge"):
        install_progress_ports(broadcast=None, emit_task_event=None)

    try:
        await background_supervisor.close()
        logger.info("Leader-owned background services stopped")
    except Exception as e:
        logger.warning(f"Failed to stop background leader: {e}")

    try:
        await application_container.close()
        logger.info("Application container closed")
    except Exception as e:
        logger.warning(f"Failed to close application container: {e}")

    # Close MCP server connections. Each one owns an AsyncExitStack inside its
    # own task, so they must be torn down here rather than left to interpreter
    # exit (stdio servers would otherwise leak child processes).
    try:
        from deeptutor.services.mcp import get_mcp_manager

        await get_mcp_manager().shutdown()
        logger.info("MCP connections closed")
    except Exception as e:
        logger.warning(f"Failed to close MCP connections: {e}")

    # Close pooled LLM SDK clients so their keep-alive sockets and transports
    # are released deterministically instead of waiting for interpreter GC.
    try:
        from deeptutor.services.llm.provider_factory import close_runtime_provider_pool

        await close_runtime_provider_pool()
        logger.info("LLM provider pool closed")
    except Exception as e:
        logger.warning(f"Failed to close LLM provider pool: {e}")

    try:
        from deeptutor.runtime.agentic.client import close_agentic_client_pool

        await close_agentic_client_pool()
        logger.info("Agentic LLM client pool closed")
    except Exception as e:
        logger.warning(f"Failed to close agentic LLM client pool: {e}")

from deeptutor.api.session_renewal import SessionRenewalMiddleware  # noqa: E402
from deeptutor.api.stream_guard import StreamGuardMiddleware  # noqa: E402
from deeptutor.services.workspace.activity import WorkspaceActivityMiddleware  # noqa: E402

app = FastAPI(
    title="DeepTutor API",
    version="1.0.0",
    lifespan=lifespan,
    # Disable automatic trailing slash redirects to prevent protocol downgrade issues
    # when deployed behind HTTPS reverse proxies (e.g., nginx).
    # Without this, FastAPI's 307 redirects may change HTTPS to HTTP.
    # See: https://github.com/HKUDS/DeepTutor/issues/112
    redirect_slashes=False,
)

from deeptutor.access.entry import Busy, Forbidden  # noqa: E402
from deeptutor.core.errors import AccessError  # noqa: E402
from deeptutor.modules.catalog import ModuleUnavailable  # noqa: E402


@app.exception_handler(AccessError)
async def access_error_handler(request: Request, exc: AccessError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers={"Retry-After": "1"} if exc.status_code == 503 else None,
    )


@app.exception_handler(Forbidden)
async def forbidden_handler(request: Request, exc: Forbidden):
    """A refusal no route translated: still refused, and retryable when undecided."""
    if isinstance(exc, Busy):
        return JSONResponse(
            status_code=503,
            content={"detail": "Access check is busy; retry shortly"},
            headers={"Retry-After": "1"},
        )
    return JSONResponse(status_code=403, content={"detail": "Access denied"})


@app.exception_handler(ModuleUnavailable)
async def module_unavailable_handler(request: Request, exc: ModuleUnavailable):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


app.add_middleware(WorkspaceActivityMiddleware)
app.add_middleware(SessionRenewalMiddleware)
app.add_middleware(StreamGuardMiddleware)

from deeptutor.access import Unauthenticated


@app.exception_handler(Unauthenticated)
async def unauthenticated_handler(request: Request, exc: Unauthenticated):
    return JSONResponse(
        status_code=401,
        content={"detail": str(exc)},
        headers={"WWW-Authenticate": "Bearer"},
    )


class RequestLanguageContextMiddleware:
    """Expose the request locale to settings readers without a request object.

    Turn preparation, capability prompts and follow-up routers call
    ``get_response_language()`` without the request. New accounts have no saved
    language, so these readers need the browser's locale in a task-local context.
    The token is reset even when streaming fails or is cancelled.

    These HTTP middlewares use pure ASGI because BaseHTTPMiddleware turns a
    client disconnect on a streaming response into "No response returned".
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        from deeptutor.services.settings.interface_settings import (
            reset_request_accept_language,
            set_request_accept_language,
        )

        request = Request(scope, receive=receive)
        token = set_request_accept_language(request.headers.get("accept-language"))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_request_accept_language(token)


class JsonErrorBoundaryMiddleware:
    """Return JSON for request errors and log genuine errors in response streams.

    An Exception handler runs in Starlette's outermost ServerErrorMiddleware,
    so its 500 responses skip CORS headers and the access log. Registered before
    CORSMiddleware and SelectiveAccessLogMiddleware, this boundary sits inside
    both and sends JSON errors back through them.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)
        response_started = False

        async def track_response_start(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, track_response_start)
        except ClientDisconnect:
            return
        except Exception as exc:
            if response_started:
                logger.error(
                    "Unhandled exception on %s %s: %s",
                    request.method,
                    request.url.path,
                    exc,
                    exc_info=True,
                )
                raise

            from deeptutor.services.settings.interface_settings import (
                language_defaults_from_request,
            )

            reference = new_reference()
            logger.error(
                "Unhandled exception %s on %s %s: %s",
                reference,
                request.method,
                request.url.path,
                exc,
                exc_info=True,
            )
            # The account and its saved language are out of reach here: both
            # are set further in, so the browser's language decides.
            language = language_defaults_from_request(request.headers.get("accept-language"))
            response = JSONResponse(
                status_code=500,
                content={
                    "detail": public_message(reference, language=language["language"]),
                    "correlation_id": reference,
                },
            )
            await response(scope, receive, send)


app.add_middleware(RequestLanguageContextMiddleware)
app.add_middleware(JsonErrorBoundaryMiddleware)


# Access logging is funneled through this one middleware. uvicorn's own
# per-request access log is disabled on every launch path (run_server.py via
# access_log=False; the launcher and Docker via `--no-access-log`), so routine
# 200s — the chatty frontend polling of /settings, /tools, /knowledge-bases,
# etc. — never reach the logs. Only non-200s are surfaced, since those are the
# ones worth seeing.
#
# The `deeptutor.access` logger gets its own INFO stdout handler rather than
# leaning on the root handlers: the root console handler runs at the global log
# level (WARNING by default), which would swallow these INFO access lines.
# propagate=False keeps them from also printing through root if the global
# level is ever lowered to INFO/DEBUG.
_access_logger = logging.getLogger("deeptutor.access")
if not any(getattr(h, "_deeptutor_access_handler", False) for h in _access_logger.handlers):
    _access_handler = logging.StreamHandler(sys.stdout)
    _access_handler.setLevel(logging.INFO)
    _access_handler.setFormatter(logging.Formatter("%(message)s"))
    _access_handler._deeptutor_access_handler = True  # type: ignore[attr-defined]
    _access_logger.addHandler(_access_handler)
    _access_logger.setLevel(logging.INFO)
    _access_logger.propagate = False


class SelectiveAccessLogMiddleware:
    """Log non-200 responses when headers are sent, without waiting for the body."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive=receive)

        async def capture_status(message: Message) -> None:
            if message["type"] == "http.response.start" and message["status"] != 200:
                _access_logger.info(
                    '%s - "%s %s HTTP/%s" %d',
                    request.client.host if request.client else "-",
                    request.method,
                    request.url.path,
                    request.scope.get("http_version", "1.1"),
                    message["status"],
                )
            await send(message)

        await self.app(scope, receive, capture_status)


app.add_middleware(SelectiveAccessLogMiddleware)


_cors_settings = _build_cors_settings()
logger.info(
    "CORS configured: mode=%s allow_origins=%s allow_origin_regex=%s",
    _cors_settings["mode"],
    _cors_settings["allow_origins"],
    _cors_settings["allow_origin_regex"],
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_settings["allow_origins"],
    allow_origin_regex=_cors_settings["allow_origin_regex"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize user directories on startup
try:
    from deeptutor.services.setup import init_user_directories

    init_user_directories()
except Exception:
    # Fallback: just create the main directory if it doesn't exist
    from deeptutor.multi_user.paths import get_admin_path_service

    user_dir = get_admin_path_service().get_public_outputs_root()
    if not user_dir.exists():
        user_dir.mkdir(parents=True)

# Runtime settings must be initialized before a router module is imported.
# The native profile defers unrelated feature schemas until their first request.
import os  # noqa: E402

from deeptutor.api.router_loader import RouterLoader  # noqa: E402

_router_loader = RouterLoader(app, lazy=False)

from deeptutor.api.module_routes import mount_module_routes  # noqa: E402

mount_module_routes(app, _router_loader)
# The bridge imports the question-bank adapter, which is mastery-owned code.
if module_enabled("mastery"):
    from deeptutor.adapters.tm_service.retrieval_endpoint import mount_tm_retrieval  # noqa: E402

    mount_tm_retrieval(app)


@app.get("/")
async def root():
    return {"message": "Welcome to DeepTutor API"}


@app.get("/health/live")
async def health_live():
    return {"status": "alive"}


@app.get("/health", include_in_schema=False)
@app.get("/health/ready")
async def health_ready(request: Request):
    if not bool(getattr(request.app.state, "ready", False)):
        return JSONResponse(status_code=503, content={"status": "not_ready"})
    container = getattr(request.app.state, "application_container", None)
    if container is None or not await container.coordinator.health():
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "reason": "coordination_unavailable"},
        )
    return {"status": "ready"}


from deeptutor.api.static_pages import mount_static_pages  # noqa: E402

mount_static_pages(app)


if __name__ == "__main__":
    from deeptutor.api.run_server import main as run_server_main

    run_server_main()
