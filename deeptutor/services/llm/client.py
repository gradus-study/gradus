# Modified by the Gradus project, 2026.
"""
LLM Client
==========

Unified LLM client for all DeepTutor services.

Note: This is a legacy interface. Prefer using the factory functions directly:
    from deeptutor.services.llm import complete, stream
"""

from collections.abc import Awaitable, Callable
import logging
from typing import cast

from .config import LLMConfig, get_llm_config


class LLMClient:
    """
    Unified LLM client for all services.

    Wraps the LLM Factory with a class-based interface.
    Prefer using factory functions (complete, stream) directly for new code.
    """

    def __init__(self, config: LLMConfig | None = None, *, configure_env: bool = True) -> None:
        """
        Initialize LLM client.

        Args:
            config: LLM configuration. If None, loads from environment.
            configure_env: Keep true for the legacy singleton facade; isolated
                override clients should not mutate process-wide SDK settings.
        """

        self.config = config or get_llm_config()
        self.logger = logging.getLogger(__name__)

        # Keep OPENAI_* env vars aligned for libraries that still read from env.
        if configure_env:
            self._setup_openai_env_vars()

    def _setup_openai_env_vars(self) -> None:
        """
        Set OpenAI environment variables for compatibility with OpenAI-style SDKs.
        """
        import os

        binding = getattr(self.config, "binding", "custom")

        # Only set env vars for OpenAI-compatible bindings
        if binding == "custom" and getattr(self.config, "api_format", "auto") != "anthropic":
            if api_key := self.config.get_api_key():
                os.environ["OPENAI_API_KEY"] = api_key
                self.logger.debug("Set OPENAI_API_KEY env var")

            if self.config.base_url:
                from .utils import sanitize_url as _sanitize

                clean_url = _sanitize(self.config.base_url)
                os.environ["OPENAI_BASE_URL"] = clean_url
                self.logger.debug(f"Set OPENAI_BASE_URL env var to {clean_url}")

    async def complete(
        self,
        prompt: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
        **kwargs: object,
    ) -> str:
        """
        Call LLM completion via Factory.

        Args:
            prompt: User prompt
            system_prompt: Optional system prompt
            history: Optional conversation history
            **kwargs: Additional arguments passed to the API

        Returns:
            LLM response text
        """
        from . import factory

        factory_complete = cast(Callable[..., Awaitable[str]], factory.complete)
        messages = history or None
        return await factory_complete(
            prompt=prompt,
            system_prompt=system_prompt or "You are a helpful assistant.",
            model=self.config.model,
            api_key=self.config.api_key,
            base_url=self.config.base_url,
            api_version=getattr(self.config, "api_version", None),
            binding=getattr(self.config, "binding", "custom"),
            reasoning_effort=getattr(self.config, "reasoning_effort", None),
            extra_headers=getattr(self.config, "extra_headers", None),
            messages=messages,
            **kwargs,
        )

    def complete_sync(
        self,
        prompt: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
        **kwargs: object,
    ) -> str:
        """
        Synchronous wrapper for complete().

        Use this when you need to call from non-async context.
        """
        import asyncio

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No running event loop -> safe to run synchronously.
            return asyncio.run(self.complete(prompt, system_prompt, history, **kwargs))

        raise RuntimeError(
            "LLMClient.complete_sync() cannot be called from a running event loop. "
            "Use `await llm.complete(...)` instead."
        )

_client: LLMClient | None = None


def get_llm_client(config: LLMConfig | None = None) -> LLMClient:
    """
    Get or create the singleton LLM client.

    Args:
        config: Optional configuration. Only used on first call.

    Returns:
        LLMClient instance
    """
    global _client
    if _client is None:
        _client = LLMClient(config)
    return _client


def reset_llm_client() -> None:
    """Reset the singleton LLM client."""
    global _client
    _client = None
    # The services-layer factory owns the actual SDK connection pools. Keep a
    # settings reload authoritative by retiring clients built from the old
    # credentials/base URL as well as this legacy facade.
    from .provider_factory import reset_runtime_provider_pool

    reset_runtime_provider_pool()
    try:
        from deeptutor.runtime.agentic.client import reset_agentic_client_pool

        reset_agentic_client_pool()
    except ImportError:
        # CLI-only/lightweight imports may never have loaded the agentic stack.
        pass
