"""FastAPI application for the standalone teaching service."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import hmac
import json
import logging
import os
import sys
import sysconfig
from types import SimpleNamespace
from typing import Annotated, Any, AsyncIterator, Dict, Mapping, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BeforeValidator, ValidationError

from .config import REPO_ROOT, ServiceConfig
from .contracts import HandoffData, StatusData
from .host import ServiceHost
from .learning import LearningEventRelay
from .schemas import LearnerRecordSummary, StreamEvent, TurnRequest
from .snapshot import SnapshotChecker
from .turn_points import TurnPointsRelay, readable_earlier_turns

# `plugin/` is the package root for `tm` (and `teaching_pipe`): the single sys.path entry the
# service needs. Tests get the same entry from tests/conftest.py (or PYTHONPATH=plugin).
PLUGIN_DIR = REPO_ROOT / "plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import teaching_pipe as _teaching_pipe
from tm.host.ports import BridgeFatalError
from tm.services.presentation import closing_delimiters
from tm.services.required_prompts import RequiredPrompts, RequiredPromptsMissing
from tm.services.turn_outcome import FAILURE_REPLIES

_VALVES_MODEL = _teaching_pipe.Pipe.Valves

from .bridge import DeepTutorBridgeFactory
from .sources import CitationSourcesRelay

log = logging.getLogger("tm_service")

_FATAL_CONTENT_PREFIXES = (
    "[管道异常]",
)


def _discard_invalid_learner_record(body: Any) -> Any:
    """Drop only an invalid optional summary before validating the full request.

    Contract models stay strict for producers and direct consumers. Do not log
    validation details: even field names can contain private learner content.
    """
    if not isinstance(body, dict):
        return body
    metadata = body.get("metadata")
    deeptutor = metadata.get("deeptutor") if isinstance(metadata, dict) else None
    if not isinstance(deeptutor, dict) or deeptutor.get("learner_record") is None:
        return body
    try:
        LearnerRecordSummary.model_validate(deeptutor["learner_record"])
    except ValidationError:
        log.warning("discarding invalid learner record summary")
        remaining = {key: value for key, value in deeptutor.items() if key != "learner_record"}
        return {**body, "metadata": {**metadata, "deeptutor": remaining}}
    return body


def _redact_text(
    message: Any, config: ServiceConfig, *, limit: Optional[int] = None
) -> str:
    safe = str(message or "")
    for value in config.secret_values():
        if value:
            safe = safe.replace(value, "[redacted]")
    return safe if limit is None else safe[:limit]


def _redact(message: Any, config: ServiceConfig) -> str:
    """Redact a bounded diagnostic string (status/error text)."""
    return _redact_text(message, config, limit=1000)


@dataclass(frozen=True)
class _TurnFailure:
    """The single ``error`` event that ends an unsuccessful turn.

    ``BridgeFatalError`` carries a contract code the caller must see (``unsupported_schema_version``); its
    message is replaced by fixed copy so an upstream body is never echoed. Every other exception stays
    ``pipeline_error`` and keeps its type + text.
    """

    code: str
    message: str

    @classmethod
    def from_exception(cls, exc: BaseException) -> "_TurnFailure":
        if isinstance(exc, BridgeFatalError):
            return cls(exc.code, "the retrieval contract version is not supported")
        return cls("pipeline_error", f"{type(exc).__name__}: {exc}")


class _SecretRedactionFilter(logging.Filter):
    """Scrub configured secrets from records emitted by pipeline loggers."""

    def __init__(self, secret_values: tuple[str, ...]) -> None:
        super().__init__()
        self._secret_values = tuple(v for v in secret_values if v)

    def filter(self, record: logging.LogRecord) -> bool:
        if not self._secret_values:
            return True
        try:
            rendered = record.getMessage()
        except Exception:  # noqa: BLE001
            rendered = str(record.msg)
        for value in self._secret_values:
            rendered = rendered.replace(value, "[redacted]")
        record.msg = rendered
        record.args = ()
        if record.exc_info and not getattr(record, "exc_text", None):
            try:
                record.exc_text = logging.Formatter().formatException(
                    record.exc_info
                )
            except Exception:  # noqa: BLE001
                pass
        for attr in ("exc_text", "stack_info"):
            text = getattr(record, attr, None)
            if not text:
                continue
            for value in self._secret_values:
                text = str(text).replace(value, "[redacted]")
            setattr(record, attr, text)
        return True


def _install_log_redaction(config: ServiceConfig) -> None:
    """Install/refresh redaction on loggers used by the teaching pipeline.

    The pipeline logs upstream errors through ``teaching_manifold``; the
    service's own diagnostics use ``tm_service``.  Filters are attached to the
    loggers (not handlers) so they also apply to records captured by pytest or
    forwarded to the root logger.
    """
    values = config.secret_values()
    for name in ("teaching_manifold", "tm_service"):
        logger = logging.getLogger(name)
        logger.filters = [
            item
            for item in logger.filters
            if not isinstance(item, _SecretRedactionFilter)
        ]
        logger.addFilter(_SecretRedactionFilter(values))


def _ndjson(event: StreamEvent, config: Optional[ServiceConfig] = None) -> str:
    line = json.dumps(event.model_dump(), ensure_ascii=False)
    if config is not None:
        # Final serialization boundary: every event type passes through here.
        for value in config.secret_values():
            if value:
                line = line.replace(value, "[redacted]")
    return line + "\n"


def _status_event(
    event: Mapping[str, Any], config: ServiceConfig
) -> Optional[StreamEvent]:
    if event.get("type") != "status":
        return None
    data = event.get("data")
    if not isinstance(data, Mapping):
        return None
    try:
        status = StatusData.model_validate(data)
    except Exception:
        return None
    return StreamEvent(
        type="status",
        data={
            **status.model_dump(),
            "description": _redact(status.description, config),
        },
    )


async def _iter_pipe_events(
    pipe: Any,
    body: Dict[str, Any],
    *,
    user: Dict[str, Any],
    metadata: Dict[str, Any],
    request: Any,
    config: ServiceConfig,
    turn: TurnRequest,
    cancel_event: Optional[asyncio.Event] = None,
) -> AsyncIterator[StreamEvent]:
    """Bridge Pipe status callbacks and text chunks to ordered service events."""
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=128)
    content_seen = False
    sent: list[str] = []
    failure: Optional[_TurnFailure] = None
    handoff: Optional[StreamEvent] = None
    learning = LearningEventRelay(turn)
    citations = CitationSourcesRelay(turn)
    points = TurnPointsRelay()

    async def emit(event: Mapping[str, Any]) -> None:
        nonlocal failure, handoff
        if event.get("type") == "handoff":
            # Held until the turn has ended: a turn that then fails must not start academic affairs.
            request = _redact_text(event["data"]["request"], config, limit=800)
            handoff = StreamEvent(type="handoff", data=HandoffData(request=request).model_dump())
            return
        if citations.handles(event):
            # buffered; forwarded right before ``done`` only when the request declared it.
            try:
                citations.add(event)
            except Exception:  # noqa: BLE001
                log.warning("sources relay failed", exc_info=True)
            return
        if points.handles(event):
            points.add(event)
            return
        if learning.handles(event):
            # Buffered and flushed right before ``done`` of a successful turn; a bad event never fails the turn.
            # ``immediate`` events (answer exposure) are streamed at once instead.
            try:
                if event.get("immediate") is True:
                    now = learning.add_now(event)
                    if now is not None:
                        await queue.put(("event", now))
                else:
                    learning.add(event)
            except Exception:  # noqa: BLE001
                log.warning("learning_event relay failed", exc_info=True)
            return
        mapped = _status_event(event, config)
        if mapped is None:
            return
        await queue.put(("event", mapped))

    async def produce() -> None:
        nonlocal content_seen, failure
        try:
            async for chunk in pipe.pipe(
                body,
                __user__=user,
                __metadata__=metadata,
                __request__=request,
                __event_emitter__=emit,
            ):
                text = chunk if isinstance(chunk, str) else str(chunk)
                if not text:
                    continue
                safe_text = _redact_text(text, config)
                reason = getattr(pipe, "_turn_failure_reason", "")
                if reason in FAILURE_REPLIES and text.strip() == FAILURE_REPLIES[reason]:
                    failure = _TurnFailure(reason, FAILURE_REPLIES[reason])
                    continue
                if safe_text.lstrip().startswith(_FATAL_CONTENT_PREFIXES):
                    failure = _TurnFailure("pipeline_error", safe_text)
                    continue
                content_seen = True
                sent.append(safe_text)
                await queue.put(
                    (
                        "event",
                        StreamEvent(type="content", data={"content": safe_text}),
                    )
                )
        except asyncio.CancelledError:
            raise
        except (GeneratorExit, KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # noqa: BLE001 - teardown can raise BaseExceptionGroup
            # A cancelled pipe may finish its background-task cleanup with a
            # BaseExceptionGroup (or another BaseException subclass).  Letting
            # that escape the producer cancels the whole ASGI task group, so
            # report it through the normal turn-failure event instead.
            log.warning("pipe producer failed", exc_info=True)
            failure = _TurnFailure.from_exception(exc)
        finally:
            # Never block producer cleanup on a full queue when the consumer
            # has already gone away (aclose/disconnect).  The consumer also
            # treats "producer done + queue drained" as terminal, so losing
            # this best-effort sentinel cannot strand it.
            try:
                queue.put_nowait(("terminal", None))
            except asyncio.QueueFull:
                pass

    producer = asyncio.create_task(produce())
    try:
        while True:
            # A full queue may have prevented the producer's best-effort
            # sentinel from being queued.  Once the task is done and every
            # queued event has been consumed, we can safely finalize.
            if producer.done() and queue.empty():
                break
            try:
                kind, value = await asyncio.wait_for(queue.get(), timeout=0.2)
            except asyncio.TimeoutError:
                continue
            if kind == "terminal":
                break
            yield value

        if failure is not None:
            yield StreamEvent(
                type="error",
                data={
                    "code": failure.code,
                    "message": _redact(failure.message, config),
                },
            )
        elif handoff is not None:
            yield handoff
        elif not content_seen:
            yield StreamEvent(
                type="error",
                data={
                    "code": "empty_response",
                    "message": "pipeline completed without content",
                },
            )
        else:
            # Every way of answering ends here, so the student always hears what was not read.
            notes = getattr(pipe, "_attachment_notes", ())
            if notes:
                yield StreamEvent(type="content", data={
                    "content": closing_delimiters("".join(sent)) + _redact_text("\n\n" + "\n\n".join(notes), config)})
            for sources_event in citations.flush():
                yield sources_event
            for points_event in points.flush():
                yield points_event
            for learning_event in learning.flush():
                yield learning_event
        yield StreamEvent(
            type="done",
            data={
                "session_id": turn.session_id,
                "turn_id": turn.turn_id,
            },
        )
    finally:
        if cancel_event is not None:
            cancel_event.set()
        if not producer.done():
            producer.cancel()
        try:
            # Bound cleanup so a pipe that suppresses cancellation cannot
            # wedge the response generator forever.
            await asyncio.wait_for(producer, timeout=2.0)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass


def create_app(
    config: Optional[ServiceConfig] = None,
    *,
    retrieval: Any = None,
    bridge: Any = None,
) -> FastAPI:
    config = config or ServiceConfig.from_env()
    # 必需提示词缺失时模型只会“照常发挥”，启动阶段就把问题挡在门外。
    try:
        RequiredPrompts(config.runtime_dir).check()
    except RequiredPromptsMissing as exc:
        raise RuntimeError(f"tm-service refuses to start: {exc}") from exc
    config.validate(valves_model=_VALVES_MODEL)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if sysconfig.get_config_var("Py_GIL_DISABLED") and sys._is_gil_enabled():
            log.warning("tm-service: the GIL was re-enabled on a free-threaded interpreter")
        yield

    app = FastAPI(title="tm-service", version="0.1.0", lifespan=lifespan)
    app.state.config = config
    app.state.retrieval = retrieval
    app.state.bridge = bridge
    _install_log_redaction(config)

    @app.middleware("http")
    async def authenticate(request: Request, call_next: Any) -> Any:
        # Authentication must run before FastAPI parses/validates the body:
        # unauthorized callers get 401 even when the JSON is malformed or
        # empty, and cannot probe the request schema.
        if request.url.path == "/v1/turns":
            header = request.headers.get("authorization", "")
            expected = f"Bearer {config.token}"
            if not hmac.compare_digest(
                header.encode("utf-8"), expected.encode("utf-8")
            ):
                return JSONResponse(
                    status_code=401, content={"detail": "Unauthorized"}
                )
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        # The default body echoes each offending input; learner-provided text must not leak.
        # into responses or logs (planner-fields contract 3.1), so only type, location and message are kept.
        detail = []
        for err in exc.errors():
            item: Dict[str, Any] = {"type": err["type"], "loc": list(err["loc"]), "msg": err["msg"]}
            ctx = {k: v for k, v in (err.get("ctx") or {}).items() if isinstance(v, int) and not isinstance(v, bool)}
            if ctx:
                item["ctx"] = ctx
            if err["type"] == "string_too_long" and isinstance(err.get("input"), str):
                item["length"] = len(err["input"])      # the actual length, never the content
            detail.append(item)
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.get("/healthz")
    async def healthz() -> Any:
        return {"status": "ok"}

    def _error_response(
        turn: TurnRequest, code: str, message: str
    ) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            yield _ndjson(
                StreamEvent(
                    type="error",
                    data={"code": code, "message": _redact(message, config)},
                ),
                config,
            )
            yield _ndjson(
                StreamEvent(
                    type="done",
                    data={
                        "session_id": turn.session_id,
                        "turn_id": turn.turn_id,
                    },
                ),
                config,
            )

        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/v1/turns")
    async def turns(
        turn: Annotated[TurnRequest, BeforeValidator(_discard_invalid_learner_record)],
        request: Request,
    ) -> StreamingResponse:
        del request
        try:
            import teaching_pipe

            snapshot_errors = SnapshotChecker.errors(turn.metadata.model_dump(exclude_unset=True))
            if snapshot_errors:
                return _error_response(
                    turn, "invalid_snapshot", "; ".join(snapshot_errors[:5])
                )
            log.info(
                "turn request fields style_card_chars=%s",
                {k: len(v) for k, v in turn.style_card.model_dump().items()},
            )
            if turn.attachments:
                log.info("turn request attachments images=%d files=%d sent_now=%d",
                         sum(item.kind == "image" for item in turn.attachments),
                         sum(item.kind == "file" for item in turn.attachments),
                         sum(item.turns_ago == 0 for item in turn.attachments))
            metadata = turn.metadata.model_dump(exclude_unset=True)
            # Persona is writer-only; saved learner information comes through the grant-scoped query.
            metadata["style_card"] = turn.style_card.model_dump()
            # Always set, so a caller's own metadata key never counts as an attachment.
            metadata["attachments"] = [item.model_dump() for item in turn.attachments]
            metadata["earlier_turns"] = readable_earlier_turns(turn)
            metadata["handoff_allowed"] = turn.handoff_allowed
            raw_tm_params = metadata.get("tm_params")
            if raw_tm_params is None:
                # `null` (or an absent key) means "no per-turn overrides".
                tm_params: Dict[str, Any] = {}
            elif isinstance(raw_tm_params, Mapping):
                tm_params = dict(raw_tm_params)
            else:
                return _error_response(
                    turn,
                    "invalid_tm_params",
                    "metadata.tm_params must be an object or null, got "
                    f"{type(raw_tm_params).__name__}",
                )
            tm_params["knowledge_bases"] = list(turn.knowledge_bases)
            metadata.update(
                {
                    "tm_params": tm_params,
                    "chat_id": turn.session_id,
                    "turn_id": turn.turn_id,
                }
            )
            user = turn.user.model_dump()
            messages = [m.model_dump() for m in turn.messages]

            host = ServiceHost(
                user_id=turn.user.id,
                retrieval=app.state.retrieval,
                knowledge_bases=turn.knowledge_bases,
                bridge=(
                    app.state.bridge.for_turn(turn)
                    if app.state.bridge
                    else None
                ),
            )
            valves = dict(config.load_valves())
            valves.update(
                {
                    "runtime_dir": str(config.runtime_dir),
                    "model_registry_path": str(config.model_registry_path),
                    "model_capabilities_path": str(config.model_capabilities_path),
                    "registry_json": config.build_registry_json(),
                    # Do not let class defaults capture unrelated environment keys;
                    # ModelRegistry/JevClient resolve the names configured above.
                    "gomodel_api_key": "",
                    "openrouter_api_key": "",
                    "systemone_api_key": "",
                }
            )
            cancel_event = asyncio.Event()
            pipe = teaching_pipe.Pipe(
                host=host,
                valves=valves,
                cancel_event=cancel_event,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("turn setup failed")
            return _error_response(
                turn,
                "pipeline_error",
                f"{type(exc).__name__}: {exc}",
            )

        local_request = SimpleNamespace(state=SimpleNamespace())
        body = {
            "model": "auto",
            "messages": messages,
        }

        async def stream() -> AsyncIterator[str]:
            try:
                async for event in _iter_pipe_events(
                    pipe,
                    body,
                    user=user,
                    metadata=metadata,
                    request=local_request,
                    config=config,
                    turn=turn,
                    cancel_event=cancel_event,
                ):
                    yield _ndjson(event, config)
            finally:
                cancel_event.set()

        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    return app


class ProductionBridgeLoader:
    """Load the production bridge only when its independent credentials exist."""

    @classmethod
    def load(cls, environ: Mapping[str, str] | None = None) -> Any:
        source = os.environ if environ is None else environ
        allow_null = source.get("TM_ALLOW_NULL_RETRIEVAL") == "1"
        bridge = DeepTutorBridgeFactory.from_env(
            source, allow_null=allow_null
        )
        if bridge is None:
            log.warning(
                "tm-service running with NullRetrieval (TM_ALLOW_NULL_RETRIEVAL=1)"
            )
        return bridge


def app() -> FastAPI:
    """Factory for ``uvicorn service.tm_service.app:app --factory``."""
    config = ServiceConfig.from_env()
    bridge = ProductionBridgeLoader.load()
    return create_app(config, bridge=bridge)
