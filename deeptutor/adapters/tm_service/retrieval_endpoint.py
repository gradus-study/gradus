"""FastAPI endpoint and conditional mount for the retrieval bridge."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine, Mapping
import hmac
import logging
import time
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from .about_me import TmAboutMeService
from .about_me_v1_contract import AboutMeRequest
from .contracts import (
    FIGURES_SCHEMA_VERSION,
    SEARCH_SCHEMA_VERSION,
    SessionSourceRequest,
    UnsupportedSchemaVersion,
    WireContractVersion,
)
from .errors import TmServiceError
from .learner_record_detail_contract import (
    LEARNER_RECORD_DETAIL_V1,
    LearnerRecordDetailRequest,
    LearnerRecordDetailResponse,
)
from .retrieval_grant import GrantError, RetrievalGrantVerifier
from .retrieval_scope import InternalUserScope, ScopeError
from .retrieval_search_v6_contract import RetrievalSearchV6Request, RetrievalSearchV6Response
from .retrieval_service import (
    FigureRetrievalRequest,
    LibrarySearchKbSearcher,
    RetrievalHttpError,
    TmRetrievalService,
    VisualAssetFigureImageSource,
)
from .retrieval_settings import TmRetrievalSettings
from .session_source import TmSessionSourceService
from .source_text import TmSourceTextService
from .source_text_v3_contract import SourceTextRequest

logger = logging.getLogger(__name__)
_ROUTE_PATH = "/internal/tm/retrieval/search"
# Figure-only selection for one blueprint step, same router and auth.
_FIGURES_PATH = "/internal/tm/retrieval/figures"
_SESSION_SOURCE_PATH = "/internal/tm/session/source"
_ABOUT_ME_PATH = "/internal/tm/learning/about_me"


class RetrievalSearchError(RetrievalHttpError):
    """In-process search failure with the HTTP error's status, code and message."""


def _build_retrieval_service(
    settings: TmRetrievalSettings,
) -> tuple[RetrievalGrantVerifier, TmRetrievalService]:
    verifier = RetrievalGrantVerifier(settings.secret, clock=time.time)
    service = TmRetrievalService(
        verifier,
        LibrarySearchKbSearcher(),
        time.time,
        figure_image_source=VisualAssetFigureImageSource(),
    )
    return verifier, service


async def search_in_process(request: RetrievalSearchV6Request) -> RetrievalSearchV6Response:
    """Search for academic callers using the complete request, including its grant.

    Args:
        request: A validated dt.retrieval_search.v6 request with a signed grant.

    Returns:
        The same response model as the HTTP search route.

    Raises:
        RetrievalSearchError: The HTTP status, code and message on failure. Missing
            or invalid bridge configuration gives 404 retrieval_not_configured,
            corresponding to an unmounted HTTP route.
    """
    try:
        settings = TmRetrievalSettings.from_env()
    except TmServiceError:
        raise RetrievalSearchError(
            404, "retrieval_not_configured", "Retrieval is not configured"
        ) from None
    if not settings.configured:
        raise RetrievalSearchError(404, "retrieval_not_configured", "Retrieval is not configured")
    try:
        _, service = _build_retrieval_service(settings)
        return await service.handle(request)
    except RetrievalHttpError as exc:
        raise RetrievalSearchError(exc.status, exc.code, exc.message) from exc
    except Exception as exc:
        raise RetrievalSearchError(500, "retrieval_failed", "Retrieval failed") from exc


async def _while_connected(request: Request, work: Coroutine[Any, Any, Any]) -> Any:
    """Stop waiting work, such as a queued photo, once the tutor has given up on the answer."""
    task = asyncio.create_task(work)
    try:
        while not (await asyncio.wait({task}, timeout=0.5))[0]:
            if await request.is_disconnected():
                raise ConnectionError("Caller disconnected")
        return task.result()
    finally:
        task.cancel()


class TmRetrievalEndpoint:
    """Bearer-authenticated adapter around ``TmRetrievalService``."""

    def __init__(
        self,
        settings: TmRetrievalSettings,
        service: TmRetrievalService,
        session_source_service: TmSessionSourceService | None = None,
        about_me_service: TmAboutMeService | None = None,
        source_text_service: TmSourceTextService | None = None,
        learner_record_detail_reader: (
            Callable[[LearnerRecordDetailRequest, str, str], Awaitable[dict]] | None
        ) = None,
        grant_verifier: RetrievalGrantVerifier | None = None,
    ) -> None:
        self._settings = settings
        self._service = service
        self._session_source_service = session_source_service
        self._about_me_service = about_me_service
        self._source_text_service = source_text_service
        if learner_record_detail_reader is not None and grant_verifier is None:
            raise ValueError("Learner record reads require a grant verifier")
        self._learner_record_detail_reader = learner_record_detail_reader
        self._grant_verifier = grant_verifier
        self._search_version = WireContractVersion(SEARCH_SCHEMA_VERSION)
        self._figures_version = WireContractVersion(FIGURES_SCHEMA_VERSION)

    def build_router(self) -> APIRouter:
        router = APIRouter()

        @router.post(_ROUTE_PATH)
        async def search(request: Request):
            if not self._bearer_is_valid(request):
                return self._error(401, "unauthorized", "Unauthorized")
            try:
                body = await request.json()
                if not isinstance(body, dict) or not isinstance(body.get("schema_version"), str):
                    return self._error(400, "bad_request", "Invalid request")
                self._search_version.accept(body)
            except UnsupportedSchemaVersion as exc:
                return self._error(exc.status, exc.code, exc.message)
            except (ValueError, TypeError):
                return self._error(400, "bad_request", "Invalid request")
            try:
                parsed = RetrievalSearchV6Request.model_validate(body)
            except ValidationError as exc:
                return self._validation_error(exc)
            except (ValueError, TypeError):
                return self._error(400, "bad_request", "Invalid request")
            try:
                result = await self._service.handle(parsed)
                return result.model_dump(mode="json", exclude_unset=True)
            except RetrievalHttpError as exc:
                return self._error(exc.status, exc.code, exc.message)
            except Exception:
                return self._error(500, "retrieval_failed", "Retrieval failed")

        @router.post(_FIGURES_PATH)
        async def figures(request: Request):
            if not self._bearer_is_valid(request):
                return self._error(401, "unauthorized", "Unauthorized")
            try:
                body = await request.json()
                self._figures_version.accept(body)
            except UnsupportedSchemaVersion as exc:
                return self._error(exc.status, exc.code, exc.message)
            except (ValueError, TypeError):
                return self._error(400, "bad_request", "Invalid request")
            try:
                parsed = FigureRetrievalRequest.model_validate(body)
            except ValidationError:
                return self._error(400, "bad_request", "Invalid request")
            except (ValueError, TypeError):
                return self._error(400, "bad_request", "Invalid request")
            try:
                # The response states its own version, exactly like the search response (a consumer reads a missing
                # value as v1 for transitional app versions).
                return self._figures_version.stamped(await self._service.handle_figures(parsed))
            except RetrievalHttpError as exc:
                return self._error(exc.status, exc.code, exc.message)
            except Exception:
                return self._error(500, "retrieval_failed", "Retrieval failed")

        session_source_service = self._session_source_service
        if session_source_service is not None:

            @router.post(_SESSION_SOURCE_PATH)
            async def session_source(request: Request):
                if not self._bearer_is_valid(request):
                    return self._error(401, "unauthorized", "Unauthorized")
                try:
                    parsed = SessionSourceRequest.model_validate(await request.json())
                except (ValueError, TypeError):
                    return self._error(400, "bad_request", "Invalid request")
                try:
                    return await session_source_service.handle(parsed)
                except RetrievalHttpError as exc:
                    return self._error(exc.status, exc.code, exc.message)
                except Exception:
                    return self._error(500, "session_source_failed", "Session source read failed")

        about_me_service = self._about_me_service
        if about_me_service is not None:

            @router.post(_ABOUT_ME_PATH)
            async def about_me(request: Request):
                if not self._bearer_is_valid(request):
                    return self._error(401, "unauthorized", "Unauthorized")
                try:
                    parsed = AboutMeRequest.model_validate(await request.json())
                except (ValueError, TypeError):
                    return self._error(400, "bad_request", "Invalid request")
                try:
                    return await about_me_service.handle(parsed)
                except RetrievalHttpError as exc:
                    return self._error(exc.status, exc.code, exc.message)
                except Exception:
                    # Validation errors may contain the saved text; never log exception details.
                    logger.warning("about_me read failed")
                    return self._error(500, "about_me_failed", "About me read failed")

        source_text_service = self._source_text_service
        if source_text_service is not None:

            @router.post("/internal/tm/source/text")
            async def source_text(request: Request):
                if not self._bearer_is_valid(request):
                    return self._error(401, "unauthorized", "Unauthorized")
                try:
                    body = await request.json()
                    WireContractVersion("dt.source_text.v3").accept(body)
                    parsed = SourceTextRequest.model_validate(body)
                except UnsupportedSchemaVersion as exc:
                    return self._error(exc.status, exc.code, exc.message)
                except (ValueError, TypeError):
                    return self._error(400, "bad_request", "Invalid request")
                try:
                    return await _while_connected(request, source_text_service.handle(parsed))
                except RetrievalHttpError as exc:
                    return self._error(exc.status, exc.code, exc.message)
                except Exception as exc:
                    # The type only: messages may quote the student's material.
                    logger.warning("source_text failed: %s", type(exc).__name__)
                    return TmSourceTextService._response("unavailable", "dependency_unavailable")

        learner_record_detail_reader = self._learner_record_detail_reader
        grant_verifier = self._grant_verifier
        if learner_record_detail_reader is not None and grant_verifier is not None:

            @router.post("/internal/tm/learning/record")
            async def learner_record_detail(request: Request):
                if not self._bearer_is_valid(request):
                    return self._error(401, "unauthorized", "Unauthorized")
                try:
                    parsed = LearnerRecordDetailRequest.model_validate(await request.json())
                except (ValueError, TypeError):
                    return self._error(400, "bad_request", "Invalid request")
                try:
                    grant = grant_verifier.verify(parsed.grant)
                    try:
                        with InternalUserScope(grant.user_id, grant.workspace):
                            return await learner_record_detail_reader(
                                parsed, grant.session_id, grant.turn_id
                            )
                    except ScopeError:
                        return LearnerRecordDetailResponse(
                            schema_version=LEARNER_RECORD_DETAIL_V1,
                            outcome="not_found",
                        ).model_dump(mode="json", exclude_none=True)
                except GrantError as exc:
                    return self._error(403, exc.code, exc.message)
                except Exception:
                    logger.warning("learner record detail read failed")
                    return self._error(500, "learner_record_failed", "Learner record read failed")

        return router

    def _bearer_is_valid(self, request: Request) -> bool:
        authorization = request.headers.get("authorization", "")
        scheme, separator, supplied = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not supplied:
            return False
        return hmac.compare_digest(
            supplied.encode("utf-8"),
            self._settings.token.encode("utf-8"),
        )

    @staticmethod
    def _validation_code(exc: ValidationError) -> str:
        """``bad_intent`` unless some error of the search request body sits outside ``intent``.

        ``intent`` was tightened from a free-form object to ``RetrievalIntentWire``; a missing ``intent_id`` or a
        wrong field type now surfaces as a request-model ``ValidationError``. Those keep the public
        ``400 bad_intent`` they had, so external logs do not see ``bad_intent ↔ bad_request`` move.
        """
        errors = exc.errors()
        if errors and all(error.get("loc") and error["loc"][0] == "intent" for error in errors):
            return "bad_intent"
        return "bad_request"

    @classmethod
    def _validation_error(cls, exc: ValidationError) -> JSONResponse:
        code = cls._validation_code(exc)
        message = "Retrieval intent is invalid" if code == "bad_intent" else "Invalid request"
        return cls._error(400, code, message)

    @staticmethod
    def _error(status: int, code: str, message: str) -> JSONResponse:
        return JSONResponse(
            status_code=status,
            content={"error": {"code": code, "message": message}},
        )


class TmRetrievalMount:
    """Create the bridge only when its independent credentials are complete."""

    @classmethod
    def mount(
        cls,
        app: FastAPI,
        environ: Mapping[str, str] | None = None,
        *,
        learner_record_detail_reader: (
            Callable[[LearnerRecordDetailRequest, str, str], Awaitable[dict]] | None
        ) = None,
    ) -> bool:
        """Mount once; the first successful call fixes all routes and callbacks.

        True confirms that the bridge is mounted, not that a newly supplied
        optional reader was installed. Repeated calls neither add optional
        routes nor replace callbacks. An unconfigured call returns False and
        does not prevent a later configured call from mounting the bridge.
        """
        try:
            settings = TmRetrievalSettings.from_env(environ)
        except TmServiceError as exc:
            logger.warning("tm retrieval bridge is not mounted: %s", exc)
            return False
        if not settings.configured:
            logger.info("tm retrieval bridge is not configured")
            return False

        registered = any(
            getattr(route, "path", None) == _ROUTE_PATH
            or any(
                getattr(nested, "path", None) == _ROUTE_PATH
                for nested in getattr(
                    getattr(route, "original_router", None),
                    "routes",
                    (),
                )
            )
            for route in app.routes
        )
        if registered:
            return True
        verifier, service = _build_retrieval_service(settings)
        app.include_router(
            TmRetrievalEndpoint(
                settings,
                service,
                TmSessionSourceService(verifier),
                TmAboutMeService(verifier),
                TmSourceTextService(verifier),
                learner_record_detail_reader=learner_record_detail_reader,
                grant_verifier=verifier,
            ).build_router()
        )
        return True


mount_tm_retrieval = TmRetrievalMount.mount

__all__ = [
    "RetrievalSearchError",
    "TmRetrievalEndpoint",
    "TmRetrievalMount",
    "mount_tm_retrieval",
    "search_in_process",
]
