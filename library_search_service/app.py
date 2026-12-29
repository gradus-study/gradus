"""Async HTTP application for the library search service."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from functools import partial
import hmac
from typing import AsyncIterator

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from library_search_service.backfill import BackfillCoordinator
from library_search_service.config import Settings
from library_search_service.contracts import (
    SCHEMA_MODELS,
    AddDocumentRequest,
    AddDocumentResponse,
    DeleteLibraryRequest,
    DeleteLibraryResponse,
    ErrorEnvelope,
    MoveDocumentRequest,
    MoveDocumentResponse,
    ReadRequest,
    ReadResponse,
    RebuildRequest,
    RebuildResponse,
    RemoveDocumentRequest,
    RemoveDocumentResponse,
    RerankRequest,
    RerankResponse,
    SearchRequest,
    SearchResponse,
    StatusRequest,
    StatusResponse,
)
from library_search_service.model_client import ModelClient, ModelSettings
from library_search_service.runner import BlockingWorkRunner
from library_search_service.search import SearchExecutor
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import (
    LibraryRegistry,
    OperationConflict,
    add_document,
    move_document,
    remove_documents,
)
from library_search_service.storage.read import ReadFailure
from library_search_service.storage.read import read as read_library
from library_search_service.storage.recall import StorageUnavailable


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Validate operator settings and initialize native worker limits before serving."""
    settings = Settings.from_environment()
    import faiss

    faiss.omp_set_num_threads(settings.omp_threads)
    app.state.settings = settings
    app.state.runner = BlockingWorkRunner(settings.worker_threads, settings.omp_threads)
    registry = LibraryRegistry(settings.data_directory)
    model_client = ModelClient(ModelSettings.from_environment())
    app.state.index_manager = VectorIndexManager(
        registry, expected_model_id=model_client.config.embed_model
    )
    app.state.model_client = model_client
    app.state.search_executor = SearchExecutor(
        app.state.index_manager, app.state.runner, model_client
    )
    app.state.backfill = BackfillCoordinator(
        app.state.index_manager, app.state.runner, model_client
    )
    preload = asyncio.create_task(app.state.runner.run_blocking(app.state.index_manager.load_all))
    app.state.preload = preload

    async def finish_startup() -> None:
        await preload
        await app.state.backfill.schedule_pending()

    startup = asyncio.create_task(finish_startup())
    app.state.startup_task = startup
    try:
        yield
    finally:
        try:
            await startup
        finally:
            try:
                await app.state.backfill.close()
            finally:
                try:
                    await model_client.aclose()
                finally:
                    app.state.runner.close()


app = FastAPI(lifespan=lifespan)


@app.exception_handler(StorageUnavailable)
async def storage_failure(_request: Request, _exc: StorageUnavailable) -> JSONResponse:
    return error_response(503, "storage_unavailable", "Library storage is unavailable.")


@app.exception_handler(OperationConflict)
async def write_conflict(_request: Request, _exc: OperationConflict) -> JSONResponse:
    return error_response(409, "operation_conflict", "The write conflicts with stored data.")


@app.exception_handler(FileNotFoundError)
async def library_missing(_request: Request, _exc: FileNotFoundError) -> JSONResponse:
    return error_response(404, "library_not_found", "The requested library does not exist.")


@app.exception_handler(RequestValidationError)
async def validation_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Return invalid requests using the published error codes without echoing input."""
    version_errors = [error for error in exc.errors() if error["loc"] == ("body", "schema_version")]
    missing_version = any(error["type"] == "missing" for error in version_errors)
    unsupported_version = bool(version_errors) and not missing_version
    if missing_version:
        return error_response(
            400, "bad_request", "The request does not match the current contract."
        )
    code = "unsupported_schema_version" if unsupported_version else "bad_request"
    return error_response(400, code, "The request does not match the current contract.")


class UnauthorizedError(Exception):
    """Raised when an internal request has no valid bearer credential."""


def error_response(status: int, code: str, message: str) -> JSONResponse:
    """Build an error response that conforms to the public error contract."""
    body = ErrorEnvelope.model_validate({"error": {"code": code, "message": message}})
    return JSONResponse(status_code=status, content=body.model_dump())


@app.exception_handler(UnauthorizedError)
async def unauthorized_handler(_request: Request, _exc: UnauthorizedError) -> JSONResponse:
    """Return authentication failures in the published error envelope."""
    return error_response(401, "unauthorized", "A valid bearer token is required.")


async def require_bearer(
    request: Request, authorization: str | None = Header(default=None)
) -> None:
    """Reject requests that do not carry the configured service token."""
    settings: Settings = request.app.state.settings
    expected = f"Bearer {settings.token}"
    if authorization is None or not hmac.compare_digest(
        authorization.encode("utf-8"), expected.encode("utf-8")
    ):
        raise UnauthorizedError


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    """Report process liveness without requiring service credentials."""
    return {"status": "ok"}


@app.post(
    "/internal/lib/search",
    response_model=SearchResponse,
    dependencies=[Depends(require_bearer)],
)
async def search(payload: SearchRequest, request: Request) -> SearchResponse:
    """Execute one validated search plan over the caller's authorized library labels."""
    return await request.app.state.search_executor.search(payload)


@app.post(
    "/internal/lib/rerank",
    response_model=RerankResponse,
    dependencies=[Depends(require_bearer)],
)
async def rerank(payload: RerankRequest, request: Request) -> RerankResponse:
    """Rerank supplied passages without reading library storage."""
    return await request.app.state.search_executor.rerank(payload)


@app.post(
    "/internal/lib/add_document",
    response_model=AddDocumentResponse,
    dependencies=[Depends(require_bearer)],
)
async def add(payload: AddDocumentRequest, request: Request) -> AddDocumentResponse:
    """Atomically replace a document and queue its optional vector backfill."""
    manager: VectorIndexManager = request.app.state.index_manager
    async with request.app.state.backfill.writing(payload.library_id):
        count = await request.app.state.runner.run_blocking(
            manager.write,
            [payload.library_id],
            add_document,
            manager.registry,
            payload.library_id,
            payload.document_key,
            payload.vector_enabled,
            [passage.model_dump() for passage in payload.passages],
            [figure.model_dump() for figure in payload.figures],
        )
        await request.app.state.backfill.schedule(payload.library_id)
    state = "queued" if payload.vector_enabled and payload.passages else "not_applicable"
    return AddDocumentResponse(
        library_id=payload.library_id,
        document_key=payload.document_key,
        passage_count=count,
        vector_backfill=state,
    )


@app.post(
    "/internal/lib/remove_document",
    response_model=RemoveDocumentResponse,
    dependencies=[Depends(require_bearer)],
)
async def remove(payload: RemoveDocumentRequest, request: Request) -> RemoveDocumentResponse:
    """Atomically remove one document or every document in a label."""
    manager: VectorIndexManager = request.app.state.index_manager
    removed, count = await request.app.state.runner.run_blocking(
        manager.write,
        [payload.library_id],
        remove_documents,
        manager.registry,
        payload.library_id,
        payload.document_key,
    )
    return RemoveDocumentResponse(removed=removed, passage_count=count)


@app.post(
    "/internal/lib/libraries/delete",
    response_model=DeleteLibraryResponse,
    dependencies=[Depends(require_bearer)],
)
async def delete_library(payload: DeleteLibraryRequest, request: Request) -> DeleteLibraryResponse:
    """Delete a library label, all its stored data, and its loaded vector index."""
    manager: VectorIndexManager = request.app.state.index_manager
    async with request.app.state.backfill.writing(payload.library_id):
        removed, count = await request.app.state.runner.run_blocking(
            manager.delete, payload.library_id
        )
    return DeleteLibraryResponse(removed=removed, passage_count=count)


@app.post(
    "/internal/lib/move_document",
    response_model=MoveDocumentResponse,
    dependencies=[Depends(require_bearer)],
)
async def move(payload: MoveDocumentRequest, request: Request) -> MoveDocumentResponse:
    """Atomically move a document, including its full-text and vector rows."""
    manager: VectorIndexManager = request.app.state.index_manager
    count = await request.app.state.runner.run_blocking(
        manager.write,
        [payload.source_library_id, payload.target_library_id],
        move_document,
        manager.registry,
        payload.source_library_id,
        payload.target_library_id,
        payload.document_key,
    )
    if count:
        await request.app.state.backfill.schedule(payload.target_library_id)
    return MoveDocumentResponse(
        document_key=payload.document_key,
        source_library_id=payload.source_library_id,
        target_library_id=payload.target_library_id,
        moved=bool(count),
        passage_count=count,
    )


@app.post(
    "/internal/lib/rebuild",
    response_model=RebuildResponse,
    responses={
        401: {"model": ErrorEnvelope},
        404: {"model": ErrorEnvelope},
    },
    dependencies=[Depends(require_bearer)],
)
async def rebuild(payload: RebuildRequest, request: Request) -> RebuildResponse:
    """Schedule a full vector index rebuild for one library label."""
    operation_id, state = await request.app.state.backfill.rebuild(payload.library_id)
    return RebuildResponse(
        library_id=payload.library_id,
        operation_id=operation_id,
        state=state,
    )


@app.post(
    "/internal/lib/status",
    response_model=StatusResponse,
    responses={401: {"model": ErrorEnvelope}},
    dependencies=[Depends(require_bearer)],
)
async def status(payload: StatusRequest, request: Request) -> StatusResponse:
    """Return contract versions and per-library preload and vector status."""
    manager: VectorIndexManager = request.app.state.index_manager
    libraries = await request.app.state.runner.run_blocking(
        partial(
            manager.statuses,
            payload.library_ids or None,
            active_operations=request.app.state.backfill.active_operations(),
        )
    )
    return StatusResponse(
        contract_versions={
            name.split(".")[1]: name.removesuffix(".json") for name in SCHEMA_MODELS
        },
        service_state=manager.service_state,
        libraries=libraries,
    )


@app.post(
    "/internal/lib/read",
    response_model=ReadResponse,
    responses={401: {"model": ErrorEnvelope}},
    dependencies=[Depends(require_bearer)],
)
async def read(payload: ReadRequest, request: Request) -> ReadResponse:
    """Return bounded passage, text, or visual reads from service storage."""
    registry: LibraryRegistry = request.app.state.index_manager.registry
    try:
        return await request.app.state.runner.run_blocking(read_library, registry, payload)
    except ReadFailure as exc:
        status_code = 400 if exc.code == "bad_request" else 404
        return error_response(status_code, exc.code, str(exc))
