"""Async HTTP application for the library search service."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hmac
from typing import AsyncIterator

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from library_search_service.config import Settings
from library_search_service.contracts import (
    SCHEMA_MODELS,
    ErrorEnvelope,
    ReadRequest,
    ReadResponse,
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
from library_search_service.storage.bm25_cache import VOCABULARY_CACHE
from library_search_service.storage.index_manager import VectorIndexManager
from library_search_service.storage.library import LibraryRegistry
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
    VOCABULARY_CACHE.max_indexes = settings.bm25_cache_indexes
    VOCABULARY_CACHE.max_terms = settings.bm25_cache_terms
    VOCABULARY_CACHE.max_bytes = settings.bm25_cache_bytes
    app.state.runner = BlockingWorkRunner(settings.worker_threads, settings.omp_threads)
    app.state.index_manager = VectorIndexManager(LibraryRegistry(settings.data_directory))
    app.state.search_executor = SearchExecutor(
        app.state.index_manager, app.state.runner, ModelClient(ModelSettings.from_environment())
    )
    preload = asyncio.create_task(app.state.runner.run_blocking(app.state.index_manager.load_all))
    try:
        yield
    finally:
        await preload
        app.state.runner.close()


app = FastAPI(lifespan=lifespan)


@app.exception_handler(StorageUnavailable)
async def storage_failure(_request: Request, _exc: StorageUnavailable) -> JSONResponse:
    return error_response(503, "storage_unavailable", "Library storage is unavailable.")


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
    "/internal/lib/status",
    response_model=StatusResponse,
    responses={401: {"model": ErrorEnvelope}},
    dependencies=[Depends(require_bearer)],
)
async def status(payload: StatusRequest, request: Request) -> StatusResponse:
    """Return contract versions and per-library preload and vector status."""
    manager: VectorIndexManager = request.app.state.index_manager
    libraries = await request.app.state.runner.run_blocking(
        manager.statuses, payload.library_ids or None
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
