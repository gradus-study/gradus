"""Legacy query/figure settings shared by the library_search retriever.

Only the *name* of the environment variable holding the JEV key is persisted.
The key value is read at request time and never stored on the config object.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import math
import os
from typing import Any

from deeptutor.services.jev.config import (
    DEFAULT_JEV_API_KEY_ENV,
    DEFAULT_JEV_MODEL,
    DEFAULT_JUDGE_TIMEOUT_SECONDS,
    JevConfig,
)
from deeptutor.services.jev_thresholds import JevThresholds

DEFAULT_QUERY_PROVIDER = "deepseek"
DEFAULT_QUERY_MODEL = "deepseek-flash"
DEFAULT_QUERY_REASONING_EFFORT = "none"
DEFAULT_QUERY_BASE_URL = "https://api.deepseek.com"
DEFAULT_TYPE_SCHEME = "noul"
DEFAULT_TYPE_THRESHOLD = JevThresholds.TYPE_PROBABILITY
DEFAULT_FIGURE_SELECTION_MODE = "image_uncaptioned"
DEFAULT_PER_QUERY_LIMIT = 24
VALID_QUERY_PROVIDERS = frozenset({"deepseek", "deeptutor"})
VALID_QUERY_REASONING_EFFORTS = frozenset({"none", "low", "high", "max"})
VALID_TYPE_SCHEMES = frozenset({"choice_rel", "noul"})
VALID_FIGURE_SELECTION_MODES = frozenset({"text", "image_uncaptioned", "image_all"})
TRACE_ENV = "DEEPTUTOR_LIBRARY_SEARCH_TRACE"
# Opt-in per-turn retrieval score trace (JSON lines, metadata only).
RETRIEVAL_SCORE_TRACE_ENV = "DEEPTUTOR_RETRIEVAL_SCORE_TRACE"
RETRIEVAL_SCORE_TRACE_PATH_ENV = "DEEPTUTOR_RETRIEVAL_SCORE_TRACE_PATH"
DEFAULT_RETRIEVAL_SCORE_TRACE_FILENAME = "retrieval_scores.jsonl"
# Experimental type index, on only when the variable is exactly "1".
TYPE_INDEX_ENV = "DEEPTUTOR_LIBRARY_SEARCH_TYPE_INDEX"
# One unified candidate cap per question.
DEFAULT_CANDIDATE_POOL = 72
CANDIDATE_POOL_MAX = 500
# KB degraded answer before web when the best qualified-type
# KB candidate reaches this J (inclusive).
DEGRADED_BEFORE_WEB_ENV = "DEEPTUTOR_LIBRARY_SEARCH_DEGRADED_BEFORE_WEB_THRESHOLD"
DEFAULT_DEGRADED_BEFORE_WEB_THRESHOLD = JevThresholds.DEGRADED_BEFORE_WEB_SCORE
# With a Q-GATE pass, final sources scoring below this JEV score are dropped.
FINAL_JEV_FLOOR_ENV = "DEEPTUTOR_LIBRARY_SEARCH_FINAL_JEV_FLOOR"
# Off by default: it would remove rows that the kb_degraded and web-recall decisions read.
DEFAULT_FINAL_JEV_FLOOR = JevThresholds.FINAL_SOURCE_FLOOR_SCORE
# Discipline filter; "auto" = on for knowledge bases whose purpose is textbook.
DISCIPLINE_FILTER_ENV = "DEEPTUTOR_LIBRARY_SEARCH_DISCIPLINE_FILTER"
DISCIPLINE_BACKFILL_MIN_ENV = "DEEPTUTOR_LIBRARY_SEARCH_DISCIPLINE_BACKFILL_MIN"
# Down-weight books selected only through an additional discipline label.
SECONDARY_LABEL_WEIGHT_ENV = "DEEPTUTOR_LIBRARY_SEARCH_SECONDARY_LABEL_WEIGHT"
DEFAULT_SECONDARY_LABEL_WEIGHT = 0.8
VALID_DISCIPLINE_FILTER_MODES = frozenset({"auto", "on", "off"})
# Window rescoring after a failed kb-level Q-GATE.
WINDOW_SEED_COUNT_ENV = "DEEPTUTOR_LIBRARY_SEARCH_WINDOW_SEED_COUNT"
WINDOW_SEED_MIN_J_ENV = "DEEPTUTOR_LIBRARY_SEARCH_WINDOW_SEED_MIN_J"
WINDOW_CHAR_LIMIT_ENV = "DEEPTUTOR_LIBRARY_SEARCH_WINDOW_CHAR_LIMIT"
DEFAULT_WINDOW_SEED_COUNT = 3
DEFAULT_WINDOW_SEED_MIN_J = JevThresholds.WINDOW_SEED_MIN_SCORE
DEFAULT_WINDOW_CHAR_LIMIT = 4000
# The pre-scoring BM25 neighbour expansion is off by default; it
# returns only when this variable is exactly "1" (A/B comparison).
LEGACY_BM25_NEIGHBOURS_ENV = "DEEPTUTOR_LIBRARY_SEARCH_LEGACY_BM25_NEIGHBOURS"
# JEV figure probability kept at or above this value (inclusive).
FIGURE_THRESHOLD_ENV = "DEEPTUTOR_LIBRARY_SEARCH_FIGURE_THRESHOLD"
DEFAULT_FIGURE_THRESHOLD = JevThresholds.FIGURE_PROBABILITY
# Unified-pool rows reserved per concept query, by that
# query's own FTS rank, before the global BM25 fill. Default 4 from the ode-10 replay.
CONCEPT_RESERVED_ROWS_ENV = "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_RESERVED_ROWS"
DEFAULT_CONCEPT_RESERVED_ROWS = 4
# At most this many concept-reserved rows in the 72-row pool.
CONCEPT_RESERVED_MAX = 48
CONCEPT_RESERVED_ROWS_MAX = 24
# Score-adaptive reservation. 0 keeps the fixed depth; a ratio in (0, 1] reserves,
# per concept query, only rows scoring at least this fraction of the query's top FTS score, and
# ``concept_reserved_rows`` is then the maximum rows per query.
CONCEPT_RESERVE_RATIO_ENV = "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_RESERVE_RATIO"
DEFAULT_CONCEPT_RESERVE_RATIO = 0.0
# Soft top-k quota; an absent concept's best row at or above this JEV (inclusive).
CONCEPT_SOFT_MIN_JEV_ENV = "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_SOFT_MIN_JEV"
DEFAULT_CONCEPT_SOFT_MIN_JEV = JevThresholds.CONCEPT_SOFT_MIN_SCORE
# A concept is covered when its best sub-question JEV is at least T (inclusive).
# T = 1.6 from a calibration run (sub-question recall 0.864, precision 1.0).
CONCEPT_COVER_MIN_JEV_ENV = "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_COVER_MIN_JEV"
DEFAULT_CONCEPT_COVER_MIN_JEV = JevThresholds.CONCEPT_COVER_MIN_SCORE
# Which intents are decomposed into concepts. "compare" (default):
# only comparison intents; every other intent runs without a decomposition call.
# "all": every intent except need_more.
CONCEPT_DECOMPOSE_SCOPE_ENV = "DEEPTUTOR_LIBRARY_SEARCH_CONCEPT_DECOMPOSE_SCOPE"
DEFAULT_CONCEPT_DECOMPOSE_SCOPE = "compare"
VALID_CONCEPT_DECOMPOSE_SCOPES = frozenset({"compare", "all"})
# Physical JEV requests per question, whatever qgate_max_calls says.
JEV_REQUEST_HARD_CAP = 48


def trace_enabled_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """The retrieval trace is on only when the variable is exactly "1"."""
    source = os.environ if environ is None else environ
    return source.get(TRACE_ENV) == "1"


def type_index_enabled_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """The type index is on only when the variable is exactly "1"."""
    source = os.environ if environ is None else environ
    return source.get(TYPE_INDEX_ENV) == "1"


def legacy_bm25_neighbours_from_env(environ: Mapping[str, str] | None = None) -> bool:
    """The old BM25 neighbour expansion is on only when the variable is exactly "1"."""
    source = os.environ if environ is None else environ
    return source.get(LEGACY_BM25_NEIGHBOURS_ENV) == "1"


def _float_in_range_or_default(
    environ: Mapping[str, str], key: str, default: float, low: float, high: float
) -> float:
    """Return an in-range finite float; anything invalid or out of range is the default."""
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and low <= value <= high else default


def _int_in_range_or_default(
    environ: Mapping[str, str], key: str, default: int, low: int, high: int
) -> int:
    """Return an in-range integer; any invalid or out-of-range value is the default."""
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        return default
    return value if low <= value <= high else default


def _bounded_int(environ: Mapping[str, str], key: str, default: int, low: int, high: int) -> int:
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip(), 10)
    except (TypeError, ValueError):
        return default
    return max(low, min(value, high))


def _positive_float(environ: Mapping[str, str], key: str, default: float) -> float:
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0 else default


@dataclass(frozen=True, slots=True)
class LibrarySearchConfig:
    """Immutable per-search settings; no credential value is stored here."""

    jev_url: str = ""
    jev_model: str = DEFAULT_JEV_MODEL
    jev_api_key_env: str = DEFAULT_JEV_API_KEY_ENV
    top_k: int = 5
    # Unified per-question cap, not per lane.
    candidate_pool: int = DEFAULT_CANDIDATE_POOL
    per_query_limit: int = DEFAULT_PER_QUERY_LIMIT
    max_queries: int = 4
    # Three lane rounds (was two); the back-fill that followed round one now runs inside the rounds.
    max_rounds: int = 3
    qgate_threshold: float = JevThresholds.QGATE_SCORE
    # Physical JEV HTTP attempts, including retries, shared by every Q-GATE
    # round, batch, and the final rerank pass.
    qgate_max_calls: int = 48
    judge_max_items: int = 36
    judge_timeout_seconds: float = DEFAULT_JUDGE_TIMEOUT_SECONDS
    query_timeout_seconds: float = 10.0
    search_timeout_seconds: float = 120.0
    query_model: str = ""
    query_provider: str = DEFAULT_QUERY_PROVIDER
    query_reasoning_effort: str = DEFAULT_QUERY_REASONING_EFFORT
    query_base_url: str = DEFAULT_QUERY_BASE_URL
    type_scheme: str = DEFAULT_TYPE_SCHEME
    type_threshold: float = DEFAULT_TYPE_THRESHOLD
    figure_retrieval: bool = True
    figure_selection_mode: str = DEFAULT_FIGURE_SELECTION_MODE
    # Figure selection threshold in [0, 1].
    figure_threshold: float = DEFAULT_FIGURE_THRESHOLD
    # Diagnostic retrieval trace, never sent to students or writers.
    trace_enabled: bool = False
    # Per-turn J score / type-decision trace, off by default.
    retrieval_score_trace: bool = False
    retrieval_score_trace_path: str = ""
    # Rerank FTS rows by a prebuilt chunk-type index (default off).
    type_index: bool = False
    # Y of "qualified-type KB max J >= y -> kb_degraded before web".
    degraded_before_web_threshold: float = DEFAULT_DEGRADED_BEFORE_WEB_THRESHOLD
    # JEV floor of the returned (final) sources; 0 disables it.
    final_jev_floor: float = DEFAULT_FINAL_JEV_FLOOR
    # "auto" (textbook KBs), "on" or "off"; back-fill threshold 0 = candidate_pool.
    discipline_filter: str = "auto"
    discipline_backfill_min: int = 0
    secondary_label_weight: float = DEFAULT_SECONDARY_LABEL_WEIGHT
    # JEV-ranked window seeds, their J floor and window size.
    window_seed_count: int = DEFAULT_WINDOW_SEED_COUNT
    window_seed_min_j: float = DEFAULT_WINDOW_SEED_MIN_J
    window_char_limit: int = DEFAULT_WINDOW_CHAR_LIMIT
    # Pre-scoring BM25 neighbour expansion, off by default.
    legacy_bm25_neighbours: bool = False
    # Rows reserved per concept query in the unified pool (0 = no reservation).
    concept_reserved_rows: int = DEFAULT_CONCEPT_RESERVED_ROWS
    # Score-adaptive reservation ratio (0 = fixed depth ``concept_reserved_rows``).
    concept_reserve_ratio: float = DEFAULT_CONCEPT_RESERVE_RATIO
    # JEV floor (inclusive) of the soft per-concept top-k seat.
    concept_soft_min_jev: float = DEFAULT_CONCEPT_SOFT_MIN_JEV
    # Coverage threshold T of a concept's best sub-question JEV.
    concept_cover_min_jev: float = DEFAULT_CONCEPT_COVER_MIN_JEV
    # "compare" (comparison intents only) or "all".
    concept_decompose_scope: str = DEFAULT_CONCEPT_DECOMPOSE_SCOPE

    def __post_init__(self) -> None:
        if self.concept_decompose_scope not in VALID_CONCEPT_DECOMPOSE_SCOPES:
            raise ValueError(f"{CONCEPT_DECOMPOSE_SCOPE_ENV} must be one of compare, all")
        if isinstance(self.per_query_limit, bool) or not isinstance(
            self.per_query_limit,
            int,
        ):
            raise ValueError("DEEPTUTOR_LIBRARY_SEARCH_PER_QUERY_LIMIT must be an integer in 1..100")
        if not 1 <= self.per_query_limit <= 100:
            raise ValueError("DEEPTUTOR_LIBRARY_SEARCH_PER_QUERY_LIMIT must be an integer in 1..100")
        if not isinstance(self.type_scheme, str) or self.type_scheme not in VALID_TYPE_SCHEMES:
            raise ValueError("DEEPTUTOR_LIBRARY_SEARCH_TYPE_SCHEME must be choice_rel or noul")
        if isinstance(self.type_threshold, bool):
            raise ValueError(
                "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD must be a finite number in (0, 1]"
            )
        try:
            type_threshold = float(self.type_threshold)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD must be a finite number in (0, 1]"
            ) from exc
        if not math.isfinite(type_threshold) or not 0.0 < type_threshold <= 1.0:
            raise ValueError(
                "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD must be a finite number in (0, 1]"
            )
        object.__setattr__(self, "type_threshold", type_threshold)
        mode = (
            str(self.figure_selection_mode).strip().casefold()
            if isinstance(self.figure_selection_mode, str)
            else ""
        )
        if mode not in VALID_FIGURE_SELECTION_MODES:
            raise ValueError(
                "DEEPTUTOR_LIBRARY_SEARCH_FIGURE_SELECTION_MODE must be "
                "text, image_uncaptioned, or image_all"
            )
        object.__setattr__(self, "figure_selection_mode", mode)
        object.__setattr__(
            self,
            "figure_threshold",
            self._checked_float(self.figure_threshold, FIGURE_THRESHOLD_ENV, 0.0, 1.0),
        )
        self._validate_routing_fields()

    @staticmethod
    def _checked_float(value: Any, name: str, low: float, high: float) -> float:
        if isinstance(value, bool):
            raise ValueError(f"{name} must be a finite number in [{low:g}, {high:g}]")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be a finite number in [{low:g}, {high:g}]") from exc
        if not math.isfinite(number) or not low <= number <= high:
            raise ValueError(f"{name} must be a finite number in [{low:g}, {high:g}]")
        return number

    def _validate_routing_fields(self) -> None:
        """Ranges of these fields; invalid values raise like the others."""
        object.__setattr__(
            self,
            "degraded_before_web_threshold",
            self._checked_float(
                self.degraded_before_web_threshold, DEGRADED_BEFORE_WEB_ENV, 0.0, 3.0
            ),
        )
        mode = (
            str(self.discipline_filter).strip().lower()
            if isinstance(self.discipline_filter, str)
            else ""
        )
        if mode not in VALID_DISCIPLINE_FILTER_MODES:
            raise ValueError(f"{DISCIPLINE_FILTER_ENV} must be auto, on or off")
        object.__setattr__(self, "discipline_filter", mode)
        minimum = self.discipline_backfill_min
        if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 0:
            raise ValueError(f"{DISCIPLINE_BACKFILL_MIN_ENV} must be an integer >= 0")
        object.__setattr__(
            self,
            "secondary_label_weight",
            self._checked_float(self.secondary_label_weight, SECONDARY_LABEL_WEIGHT_ENV, 0.0, 1.0),
        )
        object.__setattr__(
            self,
            "final_jev_floor",
            self._checked_float(self.final_jev_floor, FINAL_JEV_FLOOR_ENV, 0.0, 3.0),
        )
        object.__setattr__(
            self,
            "window_seed_min_j",
            self._checked_float(self.window_seed_min_j, WINDOW_SEED_MIN_J_ENV, 0.0, 3.0),
        )
        count = self.window_seed_count
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"{WINDOW_SEED_COUNT_ENV} must be an integer >= 1")
        limit = self.window_char_limit
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError(f"{WINDOW_CHAR_LIMIT_ENV} must be a positive integer")
        self._validate_crossch1()

    def _validate_crossch1(self) -> None:
        """Ranges of the concept reservation and soft-quota fields."""
        rows = self.concept_reserved_rows
        if (
            isinstance(rows, bool)
            or not isinstance(rows, int)
            or not 0 <= rows <= CONCEPT_RESERVED_ROWS_MAX
        ):
            raise ValueError(
                f"{CONCEPT_RESERVED_ROWS_ENV} must be an integer in 0..{CONCEPT_RESERVED_ROWS_MAX}"
            )
        object.__setattr__(
            self,
            "concept_reserve_ratio",
            self._checked_float(self.concept_reserve_ratio, CONCEPT_RESERVE_RATIO_ENV, 0.0, 1.0),
        )
        object.__setattr__(
            self,
            "concept_soft_min_jev",
            self._checked_float(self.concept_soft_min_jev, CONCEPT_SOFT_MIN_JEV_ENV, 0.0, 3.0),
        )
        object.__setattr__(
            self,
            "concept_cover_min_jev",
            self._checked_float(self.concept_cover_min_jev, CONCEPT_COVER_MIN_JEV_ENV, 0.0, 3.0),
        )

    @classmethod
    def _strict_int_from_env(
        cls,
        environ: Mapping[str, str],
        key: str,
        default: int,
        low: int,
        high: int,
    ) -> int:
        raw = environ.get(key)
        if raw is None or not str(raw).strip():
            return default
        try:
            value = int(str(raw).strip(), 10)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} must be an integer in {low}..{high}") from exc
        if not low <= value <= high:
            raise ValueError(f"{key} must be an integer in {low}..{high}")
        return value

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "LibrarySearchConfig":
        source = os.environ if environ is None else environ
        jev = JevConfig.from_env(source)
        query_provider = (
            str(source.get("DEEPTUTOR_LIBRARY_SEARCH_QUERY_PROVIDER") or DEFAULT_QUERY_PROVIDER)
            .strip()
            .lower()
        )
        if query_provider not in VALID_QUERY_PROVIDERS:
            query_provider = "invalid"
        query_reasoning_effort = (
            str(
                source.get("DEEPTUTOR_LIBRARY_SEARCH_QUERY_REASONING_EFFORT")
                or DEFAULT_QUERY_REASONING_EFFORT
            )
            .strip()
            .lower()
        )
        if query_reasoning_effort not in VALID_QUERY_REASONING_EFFORTS:
            query_reasoning_effort = "invalid"
        query_model = str(source.get("DEEPTUTOR_LIBRARY_SEARCH_QUERY_MODEL") or "").strip()
        if not query_model and query_provider == "deepseek":
            query_model = DEFAULT_QUERY_MODEL
        raw_type_scheme = source.get("DEEPTUTOR_LIBRARY_SEARCH_TYPE_SCHEME")
        type_scheme = (
            DEFAULT_TYPE_SCHEME
            if raw_type_scheme is None or not str(raw_type_scheme).strip()
            else str(raw_type_scheme).strip()
        )
        if type_scheme not in VALID_TYPE_SCHEMES:
            raise ValueError("DEEPTUTOR_LIBRARY_SEARCH_TYPE_SCHEME must be choice_rel or noul")
        raw_type_threshold = source.get("DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD")
        if raw_type_threshold is None or not str(raw_type_threshold).strip():
            type_threshold = DEFAULT_TYPE_THRESHOLD
        else:
            try:
                type_threshold = float(str(raw_type_threshold).strip())
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD must be a finite number in (0, 1]"
                ) from exc
            if not math.isfinite(type_threshold) or not 0.0 < type_threshold <= 1.0:
                raise ValueError(
                    "DEEPTUTOR_LIBRARY_SEARCH_TYPE_THRESHOLD must be a finite number in (0, 1]"
                )
        raw_figure_retrieval = source.get("DEEPTUTOR_LIBRARY_SEARCH_FIGURE_RETRIEVAL")
        figure_retrieval = (
            True
            if raw_figure_retrieval is None or not str(raw_figure_retrieval).strip()
            else str(raw_figure_retrieval).strip().casefold() not in {"0", "false", "no", "off"}
        )
        raw_figure_selection_mode = source.get("DEEPTUTOR_LIBRARY_SEARCH_FIGURE_SELECTION_MODE")
        figure_selection_mode = (
            DEFAULT_FIGURE_SELECTION_MODE
            if raw_figure_selection_mode is None or not str(raw_figure_selection_mode).strip()
            else str(raw_figure_selection_mode).strip().casefold()
        )
        if figure_selection_mode not in VALID_FIGURE_SELECTION_MODES:
            raise ValueError(
                "DEEPTUTOR_LIBRARY_SEARCH_FIGURE_SELECTION_MODE must be "
                "text, image_uncaptioned, or image_all"
            )
        return cls(
            jev_url=jev.jev_url,
            jev_model=jev.jev_model,
            jev_api_key_env=jev.jev_api_key_env,
            top_k=_bounded_int(source, "DEEPTUTOR_LIBRARY_SEARCH_TOP_K", 5, 1, 20),
            candidate_pool=_int_in_range_or_default(
                source,
                "DEEPTUTOR_LIBRARY_SEARCH_CANDIDATE_POOL",
                DEFAULT_CANDIDATE_POOL,
                1,
                CANDIDATE_POOL_MAX,
            ),
            per_query_limit=cls._strict_int_from_env(
                source,
                "DEEPTUTOR_LIBRARY_SEARCH_PER_QUERY_LIMIT",
                DEFAULT_PER_QUERY_LIMIT,
                1,
                100,
            ),
            max_queries=_bounded_int(source, "DEEPTUTOR_LIBRARY_SEARCH_MAX_QUERIES", 4, 1, 8),
            max_rounds=_bounded_int(source, "DEEPTUTOR_LIBRARY_SEARCH_MAX_ROUNDS", 3, 1, 3),
            qgate_threshold=_bounded_float(
                source,
                "DEEPTUTOR_LIBRARY_SEARCH_QGATE_THRESHOLD",
                cls().qgate_threshold,
                0.0,
                3.0,
            ),
            qgate_max_calls=_bounded_int(
                source, "DEEPTUTOR_LIBRARY_SEARCH_QGATE_MAX_CALLS", 48, 1, 128
            ),
            judge_max_items=_bounded_int(
                source, "DEEPTUTOR_LIBRARY_SEARCH_JUDGE_MAX_ITEMS", 36, 1, 100
            ),
            judge_timeout_seconds=jev.judge_timeout_seconds,
            query_timeout_seconds=_positive_float(
                source, "DEEPTUTOR_LIBRARY_SEARCH_QUERY_TIMEOUT_SECONDS", 10.0
            ),
            search_timeout_seconds=_positive_float(
                source, "DEEPTUTOR_LIBRARY_SEARCH_SEARCH_TIMEOUT_SECONDS", 120.0
            ),
            query_model=query_model,
            query_provider=query_provider,
            query_reasoning_effort=query_reasoning_effort,
            query_base_url=(
                str(
                    source.get("DEEPTUTOR_LIBRARY_SEARCH_QUERY_BASE_URL") or DEFAULT_QUERY_BASE_URL
                ).strip()
                or DEFAULT_QUERY_BASE_URL
            ),
            type_scheme=type_scheme,
            type_threshold=type_threshold,
            figure_retrieval=figure_retrieval,
            figure_selection_mode=figure_selection_mode,
            figure_threshold=_bounded_float(
                source, FIGURE_THRESHOLD_ENV, DEFAULT_FIGURE_THRESHOLD, 0.0, 1.0
            ),
            trace_enabled=trace_enabled_from_env(source),
            retrieval_score_trace=source.get(RETRIEVAL_SCORE_TRACE_ENV) == "1",
            retrieval_score_trace_path=str(
                source.get(RETRIEVAL_SCORE_TRACE_PATH_ENV) or ""
            ).strip(),
            type_index=type_index_enabled_from_env(source),
            degraded_before_web_threshold=_float_in_range_or_default(
                source,
                DEGRADED_BEFORE_WEB_ENV,
                DEFAULT_DEGRADED_BEFORE_WEB_THRESHOLD,
                0.0,
                3.0,
            ),
            discipline_filter=_discipline_filter_mode(source),
            discipline_backfill_min=_int_in_range_or_default(
                source, DISCIPLINE_BACKFILL_MIN_ENV, 0, 0, 1000
            ),
            secondary_label_weight=_float_in_range_or_default(
                source,
                SECONDARY_LABEL_WEIGHT_ENV,
                DEFAULT_SECONDARY_LABEL_WEIGHT,
                0.0,
                1.0,
            ),
            final_jev_floor=_float_in_range_or_default(
                source, FINAL_JEV_FLOOR_ENV, DEFAULT_FINAL_JEV_FLOOR, 0.0, 3.0
            ),
            window_seed_count=_int_in_range_or_default(
                source, WINDOW_SEED_COUNT_ENV, DEFAULT_WINDOW_SEED_COUNT, 1, 10
            ),
            window_seed_min_j=_float_in_range_or_default(
                source, WINDOW_SEED_MIN_J_ENV, DEFAULT_WINDOW_SEED_MIN_J, 0.0, 3.0
            ),
            window_char_limit=_int_in_range_or_default(
                source, WINDOW_CHAR_LIMIT_ENV, DEFAULT_WINDOW_CHAR_LIMIT, 1, 4000
            ),
            legacy_bm25_neighbours=legacy_bm25_neighbours_from_env(source),
            concept_reserved_rows=_int_in_range_or_default(
                source,
                CONCEPT_RESERVED_ROWS_ENV,
                DEFAULT_CONCEPT_RESERVED_ROWS,
                0,
                CONCEPT_RESERVED_ROWS_MAX,
            ),
            concept_reserve_ratio=_float_in_range_or_default(
                source, CONCEPT_RESERVE_RATIO_ENV, DEFAULT_CONCEPT_RESERVE_RATIO, 0.0, 1.0
            ),
            concept_cover_min_jev=_float_in_range_or_default(
                source, CONCEPT_COVER_MIN_JEV_ENV, DEFAULT_CONCEPT_COVER_MIN_JEV, 0.0, 3.0
            ),
            concept_soft_min_jev=_float_in_range_or_default(
                source, CONCEPT_SOFT_MIN_JEV_ENV, DEFAULT_CONCEPT_SOFT_MIN_JEV, 0.0, 3.0
            ),
            concept_decompose_scope=(
                scope
                if (scope := str(source.get(CONCEPT_DECOMPOSE_SCOPE_ENV) or "").strip().lower())
                in VALID_CONCEPT_DECOMPOSE_SCOPES
                else DEFAULT_CONCEPT_DECOMPOSE_SCOPE
            ),
        )

    def jev_api_key(self, environ: Mapping[str, str] | None = None) -> str:
        return JevConfig(jev_api_key_env=self.jev_api_key_env).jev_api_key(environ)

    def is_configured(self, environ: Mapping[str, str] | None = None) -> bool:
        return JevConfig(jev_url=self.jev_url, jev_api_key_env=self.jev_api_key_env).is_configured(
            environ
        )

    def deepseek_api_key(self, environ: Mapping[str, str] | None = None) -> str:
        """Read the writer key from process environment without persisting it."""
        source = os.environ if environ is None else environ
        return str(source.get("DEEPSEEK_API_KEY") or "").strip()


def _discipline_filter_mode(environ: Mapping[str, str]) -> str:
    raw = str(environ.get(DISCIPLINE_FILTER_ENV) or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return "on"
    if raw in {"0", "false", "no", "off"}:
        return "off"
    return "auto"


def _bounded_float(
    environ: Mapping[str, str], key: str, default: float, low: float, high: float
) -> float:
    raw = environ.get(key)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if not math.isfinite(value):
        return default
    return max(low, min(value, high))


__all__ = [
    "LibrarySearchConfig",
    "CONCEPT_RESERVE_RATIO_ENV",
    "CONCEPT_RESERVED_MAX",
    "CONCEPT_RESERVED_ROWS_ENV",
    "CONCEPT_RESERVED_ROWS_MAX",
    "CONCEPT_SOFT_MIN_JEV_ENV",
    "CONCEPT_COVER_MIN_JEV_ENV",
    "CONCEPT_DECOMPOSE_SCOPE_ENV",
    "DEFAULT_CONCEPT_DECOMPOSE_SCOPE",
    "DEFAULT_CONCEPT_COVER_MIN_JEV",
    "JEV_REQUEST_HARD_CAP",
    "DEFAULT_CONCEPT_RESERVE_RATIO",
    "DEFAULT_CONCEPT_RESERVED_ROWS",
    "DEFAULT_CONCEPT_SOFT_MIN_JEV",
    "DEFAULT_JEV_API_KEY_ENV",
    "DEFAULT_JEV_MODEL",
    "DEFAULT_FIGURE_SELECTION_MODE",
    "DEFAULT_PER_QUERY_LIMIT",
    "DEFAULT_QUERY_BASE_URL",
    "DEFAULT_QUERY_MODEL",
    "DEFAULT_QUERY_PROVIDER",
    "DEFAULT_QUERY_REASONING_EFFORT",
    "DEFAULT_TYPE_SCHEME",
    "DEFAULT_TYPE_THRESHOLD",
    "VALID_QUERY_PROVIDERS",
    "VALID_QUERY_REASONING_EFFORTS",
    "VALID_TYPE_SCHEMES",
    "VALID_FIGURE_SELECTION_MODES",
    "TRACE_ENV",
    "RETRIEVAL_SCORE_TRACE_ENV",
    "RETRIEVAL_SCORE_TRACE_PATH_ENV",
    "DEFAULT_RETRIEVAL_SCORE_TRACE_FILENAME",
    "TYPE_INDEX_ENV",
    "DEFAULT_CANDIDATE_POOL",
    "DEFAULT_DEGRADED_BEFORE_WEB_THRESHOLD",
    "DEFAULT_FINAL_JEV_FLOOR",
    "DEFAULT_FIGURE_THRESHOLD",
    "FIGURE_THRESHOLD_ENV",
    "DISCIPLINE_BACKFILL_MIN_ENV",
    "SECONDARY_LABEL_WEIGHT_ENV",
    "DEFAULT_SECONDARY_LABEL_WEIGHT",
    "DISCIPLINE_FILTER_ENV",
    "FINAL_JEV_FLOOR_ENV",
    "DEFAULT_WINDOW_CHAR_LIMIT",
    "DEFAULT_WINDOW_SEED_COUNT",
    "DEFAULT_WINDOW_SEED_MIN_J",
    "DEGRADED_BEFORE_WEB_ENV",
    "LEGACY_BM25_NEIGHBOURS_ENV",
    "WINDOW_CHAR_LIMIT_ENV",
    "WINDOW_SEED_COUNT_ENV",
    "WINDOW_SEED_MIN_J_ENV",
    "legacy_bm25_neighbours_from_env",
    "trace_enabled_from_env",
    "type_index_enabled_from_env",
]
