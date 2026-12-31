"""Web fallback settings and the model identity used by dense-index migration."""

from dataclasses import dataclass
import os

from deeptutor.services.rag.pipelines.library_search.config import (
    _float_in_range_or_default,
)

EMBED_MODEL = "BAAI/bge-m3"


@dataclass(frozen=True)
class HybridConfig:
    embed_model: str = EMBED_MODEL
    web_threshold: float = 0.5

    @classmethod
    def from_env(cls) -> "HybridConfig":
        env = os.environ
        prefix = "DEEPTUTOR_KB_HYBRID_"
        return cls(
            web_threshold=_float_in_range_or_default(env, prefix + "WEB_THRESHOLD", 0.5, 0, 1),
        )
