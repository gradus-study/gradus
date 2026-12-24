# Modified by the Gradus project, 2026.
"""RAG pipeline factory.

Selects a KB's index/retrieve engine by provider name. Available pipelines:

* ``graphrag``            — local knowledge-graph retrieval (microsoft/graphrag);
                            optional dependency, ``pip install 'deeptutor[graphrag]'``.
* ``lightrag``            — graph + vector retrieval (HKUDS/LightRAG, multimodal
                            via the LightRAG native pipeline); optional dependency,
                            ``pip install 'deeptutor[rag-lightrag]'``.
* ``lightrag-server``     — retrieval offloaded to an external, standalone
                            LightRAG server the user runs. No local index: each
                            KB is a connection pointer queried over HTTP.
* ``ima``                 — retrieval offloaded to a Tencent IMA knowledge base
                            the user curates in IMA. No local index: each KB is
                            a connection pointer queried over IMA's OpenAPI.
* ``weknora``             — retrieval offloaded to a knowledge base in a
                            self-hosted Tencent WeKnora deployment. No local
                            index or document copy; each KB is a connection
                            pointer queried over WeKnora's REST API.
* ``kiwix``               — retrieval from one ZIM already served by
                            kiwix-serve. Only matched articles are fetched;
                            no local archive or index copy is made.
* ``tm_fts``              — local page-located SQLite FTS5 retrieval. Uses no
                            embedding, vector store, LLM, or external service.
* ``cheap_first``         — rewritten FTS + optional bge-m3 recall and
                            bge-reranker ranking; FTS-only without dense artifacts.

A KB is bound to one provider at creation time; later adds and retrieval always
go through that same pipeline (enforced upstream in the knowledge router).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_PROVIDER = "cheap_first"
GRAPHRAG_PROVIDER = "graphrag"
LIGHTRAG_PROVIDER = "lightrag"
LIGHTRAG_SERVER_PROVIDER = "lightrag-server"
IMA_PROVIDER = "ima"
WEKNORA_PROVIDER = "weknora"
KIWIX_PROVIDER = "kiwix"
TM_FTS_PROVIDER = "tm_fts"
CHEAP_FIRST_PROVIDER = "cheap_first"

# Provider a newly created user KB gets when the caller names none.
NEW_KB_DEFAULT_PROVIDER = CHEAP_FIRST_PROVIDER

# Providers the factory can instantiate. Unknown / legacy strings fall back to
# the default with a re-index hint upstream.
KNOWN_PROVIDERS = frozenset(
    {
        DEFAULT_PROVIDER,
        GRAPHRAG_PROVIDER,
        LIGHTRAG_PROVIDER,
        LIGHTRAG_SERVER_PROVIDER,
        IMA_PROVIDER,
        WEKNORA_PROVIDER,
        KIWIX_PROVIDER,
        TM_FTS_PROVIDER,
        CHEAP_FIRST_PROVIDER,
    }
)

# Cached pipeline instances keyed by (kb_base_dir, provider).
_PIPELINE_CACHE: Dict[Tuple[Optional[str], str], Any] = {}


def normalize_provider_name(name: Optional[str] = None) -> str:
    """Return a known provider name, falling back to the default.

    Unknown / removed provider strings collapse to the default so a stale config
    never selects a pipeline that no longer exists.
    """
    candidate = (name or "").strip().lower()
    return candidate if candidate in KNOWN_PROVIDERS else DEFAULT_PROVIDER


def provider_uses_embedding_versions(provider: Optional[str]) -> bool:
    """Whether this provider's index versions are keyed by embedding signature.

    Surviving providers own their index identity and do not select versions
    using the globally active embedding profile.
    """
    return False


def version_matches_provider(entry: dict[str, Any], provider: Optional[str]) -> bool:
    """Return True when a version-list entry belongs to ``provider``."""
    resolved = normalize_provider_name(provider)
    entry_provider = str(entry.get("provider") or "").strip().lower()
    signature = str(entry.get("signature") or "").strip().lower()

    if resolved == CHEAP_FIRST_PROVIDER:
        # cheap_first is a query layer over the same physical tm_fts index.
        return entry_provider in {CHEAP_FIRST_PROVIDER, TM_FTS_PROVIDER} or signature in {
            CHEAP_FIRST_PROVIDER,
            TM_FTS_PROVIDER,
        }

    return entry_provider == resolved or signature == resolved


def has_ready_provider_index(kb_dir: str | Path, provider: Optional[str]) -> bool:
    """Return whether ``kb_dir`` has a ready index for ``provider``."""
    from .index_probe import has_ready_provider_index as _has_ready_provider_index

    return _has_ready_provider_index(kb_dir, provider)


def version_has_provider_output(entry: dict[str, Any], provider: Optional[str]) -> bool:
    """Return True when a version entry is ready and has real provider output."""
    from .index_probe import inspect_provider_version

    return inspect_provider_version(entry, provider).ready


def provider_failure_summary(
    kb_dir: str | Path,
    provider: Optional[str],
    *,
    limit: int = 3,
) -> str:
    """Return a short provider-specific failure summary, when available."""
    from .index_probe import provider_failure_summary as _provider_failure_summary

    return _provider_failure_summary(kb_dir, provider, limit=limit)


def _build_pipeline(provider: str, kb_base_dir: Optional[str], **kwargs: Any):
    if provider == GRAPHRAG_PROVIDER:
        from .pipelines.graphrag.pipeline import GraphRagPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return GraphRagPipeline(**kwargs)

    if provider == LIGHTRAG_PROVIDER:
        from .pipelines.lightrag.pipeline import LightRagPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return LightRagPipeline(**kwargs)

    if provider == LIGHTRAG_SERVER_PROVIDER:
        from .pipelines.lightrag_server.pipeline import LightRagServerPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return LightRagServerPipeline(**kwargs)

    if provider == IMA_PROVIDER:
        from .pipelines.ima.pipeline import ImaPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return ImaPipeline(**kwargs)

    if provider == WEKNORA_PROVIDER:
        from .pipelines.weknora.pipeline import WeKnoraPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return WeKnoraPipeline(**kwargs)

    if provider == KIWIX_PROVIDER:
        from .pipelines.kiwix.pipeline import KiwixPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return KiwixPipeline(**kwargs)

    if provider == TM_FTS_PROVIDER:
        from .pipelines.tm_fts.pipeline import TmFtsPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return TmFtsPipeline(**kwargs)

    if provider == CHEAP_FIRST_PROVIDER:
        from .pipelines.cheap_first.pipeline import CheapFirstPipeline

        if kb_base_dir is not None:
            kwargs.setdefault("kb_base_dir", kb_base_dir)
        return CheapFirstPipeline(**kwargs)

    raise ValueError(f"Unknown RAG provider: {provider}")


def get_pipeline(
    name: str = DEFAULT_PROVIDER,
    kb_base_dir: Optional[str] = None,
    **kwargs: Any,
):
    """Return a pipeline instance for ``name`` (cached when no custom kwargs)."""
    provider = normalize_provider_name(name)

    if kwargs:
        # Custom kwargs (e.g. an injected client/loader): build a fresh instance
        # and skip the cache so overrides are honoured.
        return _build_pipeline(provider, kb_base_dir, **kwargs)

    cache_key = (kb_base_dir, provider)
    if cache_key not in _PIPELINE_CACHE:
        _PIPELINE_CACHE[cache_key] = _build_pipeline(provider, kb_base_dir)
    return _PIPELINE_CACHE[cache_key]


def list_pipelines() -> List[Dict[str, Any]]:
    """Describe the available pipelines for the UI provider picker."""
    try:
        from .pipelines.ima.config import is_ima_configured

        ima_ready = is_ima_configured()
    except Exception:
        ima_ready = False

    try:
        from .pipelines.graphrag import config as graphrag_config

        graphrag_ready = graphrag_config.is_graphrag_available()
        graphrag_modes = list(graphrag_config.SUPPORTED_MODES)
        graphrag_default_mode = graphrag_config.DEFAULT_MODE
    except Exception:
        graphrag_ready, graphrag_modes, graphrag_default_mode = False, [], ""

    try:
        from .pipelines.lightrag import config as lightrag_config

        lightrag_ready = lightrag_config.is_lightrag_available()
        lightrag_modes = list(lightrag_config.SUPPORTED_MODES)
        lightrag_default_mode = lightrag_config.DEFAULT_MODE
    except Exception:
        lightrag_ready, lightrag_modes, lightrag_default_mode = False, [], ""

    try:
        from deeptutor.services.config import load_lightrag_server_settings

        from .pipelines.lightrag_server import config as lightrag_server_config

        lightrag_server_modes = list(lightrag_server_config.SUPPORTED_MODES)
        lightrag_server_default_mode = lightrag_server_config.DEFAULT_MODE
        lightrag_server_defaults_ready = bool(load_lightrag_server_settings().get("server_url"))
    except Exception:
        lightrag_server_modes, lightrag_server_default_mode = [], ""
        lightrag_server_defaults_ready = False

    # KB FTS-only retrieval needs no remote model credential.
    cheap_first_ready = True

    return [
        {
            "id": GRAPHRAG_PROVIDER,
            "name": "GraphRAG",
            "description": "Local knowledge-graph retrieval (global/local/drift/basic). Needs `pip install 'deeptutor[graphrag]'`; indexing is LLM-heavy.",
            "configured": graphrag_ready,
            "requires_api_key": False,
            "modes": graphrag_modes,
            "default_mode": graphrag_default_mode,
        },
        {
            "id": LIGHTRAG_PROVIDER,
            "name": "LightRAG",
            "description": "Graph + vector retrieval with multimodal parsing (naive/local/global/hybrid/mix). Needs `pip install 'deeptutor[rag-lightrag]'`; indexing is LLM-heavy.",
            "configured": lightrag_ready,
            "requires_api_key": False,
            "modes": lightrag_modes,
            "default_mode": lightrag_default_mode,
        },
        {
            "id": LIGHTRAG_SERVER_PROVIDER,
            "name": "LightRAG Server",
            "description": "Retrieval offloaded to an external, standalone LightRAG server you run. No local index — connect a KB to its URL and query it over HTTP (naive/local/global/hybrid/mix).",
            # Always available: it's a thin HTTP client with no install or global
            # credential. The endpoint is configured per-KB at connect time.
            "configured": True,
            "requires_api_key": False,
            "setup_required": not lightrag_server_defaults_ready,
            "modes": lightrag_server_modes,
            "default_mode": lightrag_server_default_mode,
        },
        {
            "id": IMA_PROVIDER,
            "name": "Tencent IMA",
            "description": (
                "Retrieval offloaded to a knowledge base you keep in Tencent IMA. "
                "No local index and no copy — connect a KB to its IMA library and "
                "query it over IMA's OpenAPI. Chat can also browse the library's "
                "documents, read a full source, search your IMA notes, and (when "
                "you ask) collect a web page or save a note. Uploading files still "
                "happens in IMA itself. Requires an IMA Client ID and API key."
            ),
            # A thin HTTPS client with no install; readiness is only about the
            # account credentials. The library id stays per-KB, set at connect
            # time, and a KB may pin its own credentials to reach another account.
            "configured": ima_ready,
            "requires_api_key": True,
        },
        {
            "id": WEKNORA_PROVIDER,
            "name": "WeKnora",
            "description": (
                "Retrieval offloaded to a knowledge base in your self-hosted "
                "WeKnora deployment. No local index or document copy; connect "
                "to its API URL, API key, and knowledge-base ID."
            ),
            "configured": True,
            "requires_api_key": True,
        },
        {
            "id": TM_FTS_PROVIDER,
            "name": "全文检索（TM FTS）",
            "description": (
                "本地 SQLite FTS5 全文检索，不需要 embedding。"
                "PDF 使用真实物理页码；Markdown、DOCX、TXT 使用节标题定位。"
            ),
            "configured": True,
            "requires_api_key": False,
        },
        {
            "id": CHEAP_FIRST_PROVIDER,
            "name": "全文检索（Cheap First）",
            "description": (
                "本地 FTS5 + 可选 bge-m3 混合召回与 bge-reranker 精排；"
                "不可用时保留 FTS 排序并标记降级。"
            ),
            "configured": cheap_first_ready,
            "requires_api_key": False,
        },
    ]


__all__ = [
    "DEFAULT_PROVIDER",
    "GRAPHRAG_PROVIDER",
    "LIGHTRAG_PROVIDER",
    "LIGHTRAG_SERVER_PROVIDER",
    "IMA_PROVIDER",
    "WEKNORA_PROVIDER",
    "TM_FTS_PROVIDER",
    "CHEAP_FIRST_PROVIDER",
    "KNOWN_PROVIDERS",
    "get_pipeline",
    "has_ready_provider_index",
    "list_pipelines",
    "normalize_provider_name",
    "provider_failure_summary",
    "provider_uses_embedding_versions",
    "version_has_provider_output",
    "version_matches_provider",
]
