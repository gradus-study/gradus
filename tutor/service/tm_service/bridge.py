"""HTTP client and production settings for the DeepTutor retrieval bridge."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

import httpx
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from tm.host.ports import BridgeError, BridgeFatalError, BridgeRetrievalPort
from tm.services.discipline import DisciplineVerdict
from tm.services.search_contract import SEARCH_SCHEMA_VERSION, validate_search
from tm.services.source_identity import MaterialKind
from tm.services.turn_model import (
    AboutMeResponse,
    SessionSourceRequest,
    SessionSourceResponse,
)

from .schemas import TurnRequest

FIGURES_SCHEMA_VERSION = "dt.retrieval_figures.v4"
SOURCE_TEXT_SCHEMA_VERSION = "dt.source_text.v3"
LEARNER_RECORD_DETAIL_SCHEMA_VERSION = "dt.learner_record_detail.v1"

@lru_cache
def _validator(version: str, role: str) -> Draft202012Validator:
    path = Path(__file__).resolve().parents[3] / f"contracts/{version}.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    return Draft202012Validator({"$ref": f'#/$defs/{schema["x-roles"][role]}', "$defs": schema["$defs"]})


def _validate_figures(payload: Mapping[str, Any], role: str) -> None:
    if not _validator(FIGURES_SCHEMA_VERSION, role).is_valid(payload):
        raise BridgeError("bridge_protocol", "Invalid retrieval figures payload")


_SEARCH_PATH = "/internal/tm/retrieval/search"
_FIGURES_PATH = "/internal/tm/retrieval/figures"
ABOUT_ME_PATH = "/internal/tm/learning/about_me"
LEARNER_RECORD_DETAIL_PATH = "/internal/tm/learning/record"
SOURCE_TEXT_PATH = "/internal/tm/source/text"
_MAX_REF_CHUNK_IDS = 16
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_BEARER_RE = re.compile(r"bearer", re.IGNORECASE)


@dataclass(frozen=True)
class BridgeSettings:
    """Validated bridge connection settings; the token is never rendered."""

    url: str
    token: str = field(repr=False)
    timeout_seconds: float = 150.0
    connect_timeout_seconds: float = 5.0
    # One figure call must not hold the answer as long as a search may.
    figures_timeout_seconds: float = 15.0

    def __post_init__(self) -> None:
        normalized = str(self.url or "").rstrip("/")
        if not normalized or any(char.isspace() for char in normalized):
            raise RuntimeError("TM_RETRIEVAL_URL must be an http(s) base URL")
        parsed = urlsplit(normalized)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError("TM_RETRIEVAL_URL must be an http(s) base URL")
        if not str(self.token or ""):
            raise RuntimeError("TM_RETRIEVAL_TOKEN is required")
        if not self._positive_finite(self.timeout_seconds):
            raise RuntimeError(
                "TM_RETRIEVAL_TIMEOUT_SECONDS must be a positive finite number"
            )
        if not self._positive_finite(self.figures_timeout_seconds):
            raise RuntimeError(
                "TM_FIGURES_TIMEOUT_SECONDS must be a positive finite number"
            )
        if not self._positive_finite(self.connect_timeout_seconds):
            raise RuntimeError("connect timeout must be a positive finite number")
        object.__setattr__(self, "url", normalized)
        object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))
        object.__setattr__(
            self, "figures_timeout_seconds", float(self.figures_timeout_seconds)
        )
        object.__setattr__(
            self, "connect_timeout_seconds", float(self.connect_timeout_seconds)
        )

    @staticmethod
    def _positive_finite(value: Any) -> bool:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False
        return math.isfinite(number) and number > 0

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> BridgeSettings | None:
        url = str(environ.get("TM_RETRIEVAL_URL") or "").strip()
        token = str(environ.get("TM_RETRIEVAL_TOKEN") or "").strip()
        if not url and not token:
            return None
        if not url or not token:
            raise RuntimeError(
                "TM_RETRIEVAL_URL and TM_RETRIEVAL_TOKEN must be configured together"
            )
        if len(token) < 16:
            raise RuntimeError(
                "TM_RETRIEVAL_TOKEN must be at least 16 characters"
            )
        service_token = str(environ.get("TM_SERVICE_TOKEN") or "")
        if service_token and token == service_token:
            raise RuntimeError(
                "TM_RETRIEVAL_TOKEN must differ from TM_SERVICE_TOKEN"
            )
        raw_timeout = str(
            environ.get("TM_RETRIEVAL_TIMEOUT_SECONDS") or "150"
        )
        try:
            timeout = float(raw_timeout)
        except ValueError:
            raise RuntimeError(
                "TM_RETRIEVAL_TIMEOUT_SECONDS must be a positive finite number"
            ) from None
        raw_figures_timeout = str(
            environ.get("TM_FIGURES_TIMEOUT_SECONDS") or "15"
        )
        try:
            figures_timeout = float(raw_figures_timeout)
        except ValueError:
            raise RuntimeError(
                "TM_FIGURES_TIMEOUT_SECONDS must be a positive finite number"
            ) from None
        return cls(
            url=url,
            token=token,
            timeout_seconds=timeout,
            figures_timeout_seconds=figures_timeout,
        )


class DeepTutorBridgeClient(BridgeRetrievalPort):
    """One-turn client for the authenticated DeepTutor internal endpoint."""

    #: ``learner_hint`` limits from ``dt.retrieval_search.v5``.
    LEARNER_HINT_DISCIPLINE_CHARS = 64
    LEARNER_HINT_DISCIPLINES = 20
    #: The most ids ``exclude_chunk_ids`` of ``dt.retrieval_search.v5`` may hold.
    MAX_EXCLUDED_IDS = 200

    #: Error codes that make the whole turn uncontinuable (contract/version incompatibility). Everything else
    #: stays degradable: a narrower request or an answer without that optional field may still be correct.
    FATAL_CODES = frozenset({"unsupported_schema_version"})
    FATAL_RESPONSE_VERSIONS = frozenset({SEARCH_SCHEMA_VERSION, FIGURES_SCHEMA_VERSION})

    def __init__(
        self,
        settings: BridgeSettings,
        grant: str | None,
        workspace: str,
        user_id: str,
        turn_id: str,
        kb_names: list[str] | tuple[str, ...],
        learner_hint: Mapping[str, Any] | None = None,
        discipline: DisciplineVerdict | Mapping[str, Any] | None = None,
        session_id: str = "",
    ) -> None:
        self.settings = settings
        self.grant = grant
        self.workspace = workspace
        self.user_id = user_id
        self.turn_id = turn_id
        self.session_id = session_id
        self.kb_names = list(kb_names)
        # The learner's learned_disciplines profile, a preference for the app's search scope.
        self.learner_hint = self._clean_learner_hint(learner_hint)
        # Per-turn discipline verdict shared by search and figures.
        self.discipline: DisciplineVerdict | Mapping[str, Any] | None = discipline

    def _attach_discipline(
        self, body: dict[str, Any], discipline: DisciplineVerdict | Mapping[str, Any] | None
    ) -> None:
        wire_disc = DisciplineVerdict.wire_of(discipline if discipline is not None else self.discipline)
        if wire_disc is not None:
            body["discipline"] = wire_disc

    def set_discipline(
        self, discipline: DisciplineVerdict | Mapping[str, Any] | None
    ) -> None:
        """Bind the per-turn discipline verdict used by ``search`` and ``figures``."""
        self.discipline = discipline

    @classmethod
    def _clean_learner_hint(
        cls, raw: Mapping[str, Any] | None
    ) -> dict[str, Any] | None:
        """Bound and normalize an optional wire ``learner_hint``; ``None`` when nothing is usable."""
        if not isinstance(raw, Mapping):
            return None
        learned = raw.get("learned_disciplines")
        if isinstance(learned, str):
            learned = [learned]
        if not isinstance(learned, (list, tuple)):
            learned = ()
        values: list[str] = []
        for value in learned:
            if not isinstance(value, str):
                continue
            text = value.strip()[: cls.LEARNER_HINT_DISCIPLINE_CHARS]
            if text and text not in values:
                values.append(text)
            if len(values) >= cls.LEARNER_HINT_DISCIPLINES:
                break
        if not values:
            return None
        return {"learned_disciplines": values}

    async def search(
        self,
        *,
        query: str,
        material_kind: MaterialKind,
        intent: Mapping[str, Any],
        top_k: int,
        scope: Mapping[str, Any] | None = None,
        discipline: DisciplineVerdict | Mapping[str, Any] | None = None,
        exclude_chunk_ids: Sequence[str] = (),
        exclude_asset_ids: Sequence[str] = (),
    ) -> Mapping[str, Any]:
        """Retrieval search. ``material_kind`` says what is wanted, never where to look; everything that
        describes a reference is left out of a ``from_student`` request. ``scope`` (exercise turns only) is the hard filter
        ``{"document_keys", "page_index_start", "page_index_end", "exclude_document_keys"}`` (page bounds only with
        exactly one document key and start <= end). A rejected scope must never be widened.
        """
        if not self.grant:
            raise BridgeError("grant_missing", "Retrieval grant is missing")
        body: dict[str, Any] = {
            "schema_version": SEARCH_SCHEMA_VERSION,
            "grant": self.grant,
            "user_id": self.user_id,
            "workspace": self.workspace,
            "turn_id": self.turn_id,
            "kb_names": list(self.kb_names),
            "query": query,
            "material_kind": material_kind,
            "top_k": top_k,
        }
        if exclude_chunk_ids:
            # The latest ones: what was given last is likeliest to match again.
            body["exclude_chunk_ids"] = list(exclude_chunk_ids)[-self.MAX_EXCLUDED_IDS:]
        if material_kind == "from_student":
            return await self._search_post(body)
        if exclude_asset_ids:
            body["exclude_asset_ids"] = list(exclude_asset_ids)[-self.MAX_EXCLUDED_IDS:]
        body["intent"] = dict(intent)
        self._attach_discipline(body, discipline)
        if self.learner_hint is not None:
            body["learner_hint"] = dict(self.learner_hint)
        prefer, wire_scope = self._wire_scope(scope)
        if prefer:
            body["prefer_document_keys"] = prefer      # with scope: only reorders inside it
        if wire_scope is not None:
            body["scope"] = wire_scope
        return await self._search_post(body)

    @staticmethod
    def _wire_scope(scope: Mapping[str, Any] | None) -> tuple[list[str], dict[str, Any] | None]:
        """Return ranking preferences and the independent hard scope."""
        if not isinstance(scope, Mapping):
            return [], None
        out: dict[str, Any] = {}
        for key in ("document_keys", "exclude_document_keys"):
            values = list(dict.fromkeys(str(v) for v in scope.get(key) or () if str(v).strip()))
            if values:
                out[key] = values[:50]
        start, end = scope.get("page_index_start"), scope.get("page_index_end")
        bounds_ok = (
            len(out.get("document_keys") or ()) == 1
            and all(isinstance(v, int) and not isinstance(v, bool) for v in (start, end))
            and start <= end
        )
        prefer = [str(v) for v in scope.get("prefer_document_keys") or () if str(v).strip()][:50]
        prefer = prefer or list(out.get("document_keys") or ())
        if bounds_ok:
            out["page_index_start"], out["page_index_end"] = start, end
        elif start is not None or end is not None:
            # A one-sided or inverted span: never a document-only hard scope, only the exclusions (the
            # book stays a preference).
            out.pop("document_keys", None)
        return prefer, (out or None)

    async def _search_post(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        validate_search(body, "request")
        return await self._post(
            _SEARCH_PATH,
            body,
            list_key="sources",
            schema_version=SEARCH_SCHEMA_VERSION,
            label="Retrieval endpoint",
            timeout_seconds=self.settings.timeout_seconds,
        )

    async def figures(
        self,
        *,
        query: str,
        step_text: str,
        ref_chunk_ids: Sequence[str],
        discipline: DisciplineVerdict | Mapping[str, Any] | None = None,
        include_images: bool = False,
        mode: str = "select",
    ) -> Mapping[str, Any]:
        """One step's figures from ``POST /internal/tm/retrieval/figures``.

        Same authentication, grant, scope and error envelope as :meth:`search`.
        ``include_images`` is sent only when true (the DeepTutor request model
        is ``extra="forbid"`` and accepts ``include_images``).
        ``mode`` is required on every request: ``"select"`` is the judged pick,
        ``"candidates"`` the step's unjudged coarse candidates for the planner.
        """
        if not self.grant:
            raise BridgeError("grant_missing", "Retrieval grant is missing")
        ids = [
            chunk_id
            for value in (ref_chunk_ids or ())
            if (chunk_id := str(value).strip())
        ][:_MAX_REF_CHUNK_IDS]
        if not ids:
            raise BridgeError("ref_chunk_ids_missing", "No chunk id for this step")
        body: dict[str, Any] = {
            "schema_version": FIGURES_SCHEMA_VERSION,
            "grant": self.grant,
            "user_id": self.user_id,
            "workspace": self.workspace,
            "turn_id": self.turn_id,
            "kb_names": list(self.kb_names),
            "query": str(query or "")[:800],
            "step_text": str(step_text or ""),
            "ref_chunk_ids": ids,
            "mode": mode,
        }
        self._attach_discipline(body, discipline)
        if include_images is True:
            body["include_images"] = True
        _validate_figures(body, "request")
        return await self._post(
            _FIGURES_PATH,
            body,
            list_key="figures",
            schema_version=FIGURES_SCHEMA_VERSION,
            label="Figures endpoint",
            timeout_seconds=self.settings.figures_timeout_seconds,
        )

    async def _post(
        self,
        path: str,
        body: Mapping[str, Any],
        *,
        list_key: str | None,
        schema_version: str,
        label: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        headers = {"Authorization": f"Bearer {self.settings.token}"}
        timeout = httpx.Timeout(
            timeout_seconds,
            connect=self.settings.connect_timeout_seconds,
        )
        try:
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
            ) as client:
                response = await client.post(
                    self.settings.url + path,
                    json=dict(body),
                    headers=headers,
                )
        except (httpx.TimeoutException, TimeoutError):
            raise BridgeError(
                "bridge_timeout", f"{label} timed out"
            ) from None
        except httpx.RequestError:
            raise BridgeError(
                "bridge_unreachable", f"{label} is unreachable"
            ) from None
        if not 200 <= response.status_code < 300:
            raise self._http_error(response, label)
        try:
            payload = response.json()
        except ValueError:
            raise BridgeError(
                "bridge_protocol",
                f"{label} returned invalid JSON",
                response.status_code,
            ) from None
        if not isinstance(payload, Mapping):
            raise BridgeError(
                "bridge_protocol",
                f"{label} response has no {list_key} list",
                response.status_code,
            )
        # A search response must state its version. For search and figures the version is decided before the payload shape:
        # a response whose list key was missing or
        # renamed must still end the turn (a renamed key is exactly what a new contract version does), not
        # degrade to ``bridge_protocol``. A non-string version stays a protocol error, never fatal.
        version = payload.get("schema_version")
        if (
            schema_version in self.FATAL_RESPONSE_VERSIONS
            and version != schema_version
            and isinstance(version, str)
        ):
            raise BridgeFatalError(
                "unsupported_schema_version",
                "The retrieval contract version is not supported by this service",
                response.status_code,
            )
        if list_key is not None and not isinstance(payload.get(list_key), list):
            raise BridgeError(
                "bridge_protocol",
                f"{label} response has no {list_key} list",
                response.status_code,
            )
        # A fatal-contract response with a non-string version also lands here.
        if version != schema_version:
            raise BridgeError(
                "bridge_protocol",
                f"{label} response has an unsupported schema_version",
                response.status_code,
            )
        if schema_version == SEARCH_SCHEMA_VERSION:
            try:
                validate_search(payload, "response")
            except BridgeError as exc:
                raise type(exc)(exc.code, exc.message, response.status_code) from None
        elif schema_version == FIGURES_SCHEMA_VERSION:
            try:
                _validate_figures(payload, "response")
            except BridgeError as exc:
                raise type(exc)(exc.code, exc.message, response.status_code) from None
        return payload

    async def session_source(self, *, archive_id: str, offset: int = 0) -> Mapping[str, Any]:
        """Use this turn's retrieval identity and grant; session reads never widen the scope."""
        if not self.grant:
            raise BridgeError("grant_missing")
        body = SessionSourceRequest(
            grant=self.grant, user_id=self.user_id, turn_id=self.turn_id,
            archive_id=archive_id, offset=offset)
        payload = await self._post(
            "/internal/tm/session/source", body.model_dump(), list_key=None,
            schema_version="dt.session_source.v1", label="Session source endpoint",
            timeout_seconds=min(10.0, self.settings.timeout_seconds))
        try:
            page = SessionSourceResponse.model_validate(payload)
        except ValidationError:
            raise BridgeError("bridge_protocol") from None
        if page.archive_id != archive_id or page.offset != offset:
            raise BridgeError("bridge_protocol")
        return page.model_dump()

    async def source_text(self, *, document_id: str, page_index: int | None = None,
                          pictures: int = 4, rotation: int = 0,
                          timeout_seconds: float = 15.0) -> Mapping[str, Any]:
        """Read one attachment of this conversation; every documented outcome is returned, not raised."""
        if not self.grant:
            raise BridgeError("grant_missing")
        body: dict[str, Any] = {
            "schema_version": SOURCE_TEXT_SCHEMA_VERSION, "grant": self.grant,
            "user_id": self.user_id, "turn_id": self.turn_id,
            "material": {"document_id": document_id},
            "range": ({"kind": "all"} if page_index is None else
                      {"kind": "pages", "page_start": page_index, "page_end": page_index + 1}),
            "include_page_images": pictures > 0,
            "image_rotation": rotation,
        }
        if pictures > 0:
            body["max_page_images"] = pictures
        if not _validator(SOURCE_TEXT_SCHEMA_VERSION, "request").is_valid(body):
            raise BridgeError("bridge_protocol")
        payload = await self._post(
            SOURCE_TEXT_PATH, body, list_key=None, schema_version=SOURCE_TEXT_SCHEMA_VERSION,
            label="Source text endpoint",
            timeout_seconds=min(timeout_seconds, self.settings.timeout_seconds))
        material = payload.get("material")
        if (not _validator(SOURCE_TEXT_SCHEMA_VERSION, "response").is_valid(payload)
                or isinstance(material, Mapping) and material.get("document_id") != document_id):
            raise BridgeError("bridge_protocol")
        return payload

    async def about_me(self) -> Mapping[str, Any]:
        """The grant alone selects the learner; never request drafts or candidate preferences."""
        if not self.grant:
            raise BridgeError("grant_missing")
        payload = await self._post(
            ABOUT_ME_PATH, {"schema_version": "dt.about_me.v1", "grant": self.grant},
            list_key=None, schema_version="dt.about_me.v1", label="About me endpoint",
            timeout_seconds=min(10.0, self.settings.timeout_seconds))
        try:
            return AboutMeResponse.model_validate(payload).model_dump()
        except ValidationError:
            raise BridgeError("bridge_protocol") from None

    async def learner_record_detail(
        self, *, ref: str, page: int | None = None
    ) -> Mapping[str, Any]:
        """Read one issued ref; the grant alone selects the learner and turn.

        Invalid requests never leave the client. Invalid or mismatched responses
        raise BridgeError rather than becoming learner material.
        """
        if not self.grant:
            raise BridgeError("grant_missing")
        body: dict[str, Any] = {
            "schema_version": LEARNER_RECORD_DETAIL_SCHEMA_VERSION,
            "grant": self.grant,
            "ref": ref,
        }
        if page is not None:
            body["page"] = page
        if not _validator(LEARNER_RECORD_DETAIL_SCHEMA_VERSION, "request").is_valid(body):
            raise BridgeError("bridge_protocol")
        payload = await self._post(
            LEARNER_RECORD_DETAIL_PATH, body, list_key=None,
            schema_version=LEARNER_RECORD_DETAIL_SCHEMA_VERSION,
            label="Learner record endpoint",
            timeout_seconds=min(10.0, self.settings.timeout_seconds),
        )
        if not _validator(LEARNER_RECORD_DETAIL_SCHEMA_VERSION, "response").is_valid(payload):
            raise BridgeError("bridge_protocol")
        if payload["outcome"] == "ok":
            detail = payload["detail"]
            prefix = {"mastery": "m", "trait": "t", "conversation": "c"}[detail["kind"]]
            if detail["ref"] != ref or not ref.startswith(prefix):
                raise BridgeError("bridge_protocol")
            if detail["kind"] == "conversation" and detail["page"] != (page or 1):
                raise BridgeError("bridge_protocol")
        return payload

    def _http_error(
        self, response: httpx.Response, label: str = "Retrieval endpoint"
    ) -> BridgeError:
        status = response.status_code
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            pass
        error = payload.get("error") if isinstance(payload, Mapping) else None
        error = error if isinstance(error, Mapping) else {}
        code = str(error.get("code") or "")
        if not _CODE_RE.fullmatch(code) or code in {
            self.settings.token,
            self.grant or "",
        }:
            code = f"bridge_http_{status}"
        if status == 401:
            code = "unauthorized"
        message = self._safe_message(
            error.get("message") or f"{label} returned HTTP {status}"
        )
        if code in self.FATAL_CODES:
            return BridgeFatalError(code, message[:500], status)
        return BridgeError(code, message[:500], status)

    def _safe_message(self, value: Any) -> str:
        message = str(value or "")
        for secret in (self.settings.token, self.grant or ""):
            if secret:
                message = message.replace(secret, "[redacted]")
        return _BEARER_RE.sub("[redacted]", message)


class DeepTutorBridgeFactory:
    """Create a request-bound client for each teaching turn."""

    def __init__(self, settings: BridgeSettings) -> None:
        self.settings = settings

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        allow_null: bool,
    ) -> DeepTutorBridgeFactory | None:
        source = os.environ if environ is None else environ
        settings = BridgeSettings.from_env(source)
        if settings is not None:
            return cls(settings)
        if allow_null:
            return None
        raise RuntimeError(
            "TM_RETRIEVAL_URL/TM_RETRIEVAL_TOKEN are required; "
            "set TM_ALLOW_NULL_RETRIEVAL=1 only for development/tests"
        )

    def for_turn(self, turn: TurnRequest) -> DeepTutorBridgeClient:
        return DeepTutorBridgeClient(
            self.settings,
            turn.retrieval_grant,
            turn.workspace,
            turn.user.id,
            turn.turn_id,
            turn.knowledge_bases,
            learner_hint=self._learner_hint_of(turn),
            session_id=turn.session_id,
        )

    @classmethod
    def _learner_hint_of(cls, turn: TurnRequest) -> dict[str, Any] | None:
        """Any learned disciplines already present in turn metadata."""
        metadata = turn.metadata.model_dump()
        deeptutor = metadata.get("deeptutor")
        if not isinstance(deeptutor, Mapping):
            return None
        course = deeptutor.get("course")
        course = course if isinstance(course, Mapping) else {}
        learned = course.get("learned_disciplines")
        if not isinstance(learned, (list, tuple)):
            learned = deeptutor.get("learned_disciplines")
        return DeepTutorBridgeClient._clean_learner_hint(
            {"learned_disciplines": learned}
        )


__all__ = [
    "BridgeSettings",
    "DeepTutorBridgeClient",
    "DeepTutorBridgeFactory",
]
