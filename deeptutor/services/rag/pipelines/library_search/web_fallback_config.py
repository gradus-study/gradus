"""Web fallback match-score threshold."""

from dataclasses import dataclass
import os

from deeptutor.services.rag.pipelines.library_search.config import (
    _float_in_range_or_default,
)


@dataclass(frozen=True)
class WebFallbackConfig:
    web_threshold: float = 0.5

    @classmethod
    def from_env(cls) -> "WebFallbackConfig":
        env = os.environ
        prefix = "DEEPTUTOR_KB_HYBRID_"
        return cls(
            web_threshold=_float_in_range_or_default(env, prefix + "WEB_THRESHOLD", 0.5, 0, 1),
        )
