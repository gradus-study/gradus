"""Settings for KB hybrid recall; credentials are read only at request time."""

from dataclasses import dataclass
import os
from urllib.parse import urlsplit

from deeptutor.services.rag.pipelines.library_search.config import (
    _float_in_range_or_default,
    _int_in_range_or_default,
)

EMBED_MODEL = "BAAI/bge-m3"
RERANK_MODEL = "BAAI/bge-reranker-v2-m3"


def endpoint_url(raw: str) -> str:
    """Accept explicit HTTP endpoints without embedded credentials."""
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("endpoint_url_invalid")
    return raw


@dataclass(frozen=True)
class HybridConfig:
    embed_url: str = ""
    rerank_url: str = ""
    embed_model: str = EMBED_MODEL
    rerank_model: str = RERANK_MODEL
    key_env: str = "SILICONFLOW_API_KEY"
    concurrency: int = 2
    queue_size: int = 64
    attempts: int = 4
    timeout: float = 15.0
    web_threshold: float = 0.5

    @classmethod
    def from_env(cls) -> "HybridConfig":
        env = os.environ
        prefix = "DEEPTUTOR_KB_HYBRID_"
        return cls(
            embed_url=env.get("DEEPTUTOR_KB_EMBED_URL", "").strip(),
            rerank_url=env.get("DEEPTUTOR_KB_RERANK_URL", "").strip(),
            embed_model=env.get("DEEPTUTOR_KB_EMBED_MODEL", "").strip() or EMBED_MODEL,
            rerank_model=env.get("DEEPTUTOR_KB_RERANK_MODEL", "").strip() or RERANK_MODEL,
            key_env=env.get("DEEPTUTOR_KB_API_KEY_ENV", "SILICONFLOW_API_KEY").strip(),
            concurrency=_int_in_range_or_default(env, prefix + "CONCURRENCY", 2, 1, 32),
            queue_size=_int_in_range_or_default(env, prefix + "QUEUE_SIZE", 64, 1, 4096),
            attempts=_int_in_range_or_default(env, prefix + "ATTEMPTS", 4, 1, 10),
            timeout=_float_in_range_or_default(env, prefix + "TIMEOUT", 15.0, 0.1, 120),
            web_threshold=_float_in_range_or_default(env, prefix + "WEB_THRESHOLD", 0.5, 0, 1),
        )
