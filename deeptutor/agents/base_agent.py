#!/usr/bin/env python
# Modified by the Gradus project, 2026.
"""
Unified BaseAgent - Base class for all module agents.

This is the single source of truth for agent base functionality across:
- solve module
- research module
- question module (unified in Jan 2026 refactor)
"""

from abc import ABC, abstractmethod
import inspect
import logging
import time
from typing import Any, AsyncGenerator, Awaitable, Callable

from deeptutor.config.settings import settings
from deeptutor.logging import LLMStats
from deeptutor.services.config import get_agent_params
from deeptutor.services.llm import (
    StreamOutcome,
    get_llm_config,
    get_token_limit_kwargs,
    prepare_multimodal_messages,
    supports_response_format,
)
from deeptutor.services.llm import stream as llm_stream
from deeptutor.services.prompt import append_language_directive, get_prompt_manager
from deeptutor.services.prompt.language import language_directive
from deeptutor.services.public_errors import error_text


class BaseAgent(ABC):
    """
    Unified base class for all module agents.

    This class provides:
    - LLM configuration management (api_key, base_url, model)
    - Agent parameters (temperature, max_tokens) from agents.yaml
    - Prompt loading via PromptManager
    - Unified LLM call interface
    - Token tracking (supports TokenTracker, LLMStats, or singleton tracker)
    - Logging

    Subclasses must implement the `process()` method.
    """

    # Shared LLMStats tracker for each module (class-level)
    _shared_stats: dict[str, LLMStats] = {}
    TraceCallback = Callable[[dict[str, Any]], Awaitable[None] | None]

    def __init__(
        self,
        module_name: str,
        agent_name: str,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        api_version: str | None = None,
        language: str = "zh",
        binding: str | None = None,
        config: dict[str, Any] | None = None,
        token_tracker: Any | None = None,
        log_dir: str | None = None,
    ):
        """
        Initialize base Agent.

        Args:
            module_name: Module name (chat/research/question)
            agent_name: Agent name (e.g., "agentic_chat", "note_agent")
            api_key: API key (optional, defaults to environment variable)
            base_url: API endpoint (optional, defaults to environment variable)
            model: Model name (optional, defaults to environment variable)
            api_version: API version for Azure OpenAI (optional)
            language: Language setting ('zh' | 'en'), default 'zh'
            binding: Provider binding type (optional, defaults to 'openai')
            config: Optional configuration dictionary
            token_tracker: Optional external TokenTracker instance
            log_dir: Optional log directory path
        """
        self.module_name = module_name
        self.agent_name = agent_name
        self.language = language
        self._trace_callback: BaseAgent.TraceCallback | None = None
        # Ensure config is always a dict (not a dataclass like LLMConfig)
        if config is None:
            self.config = {}
        elif isinstance(config, dict):
            self.config = config
        else:
            # If config is a dataclass (like LLMConfig), convert to empty dict
            # The actual LLM config should be loaded via get_llm_config()
            self.config = {}

        # Load agent parameters from unified config (agents.yaml)
        self._agent_params = get_agent_params(module_name)

        # Load LLM configuration
        try:
            env_llm = get_llm_config()
            self.api_key = api_key or env_llm.api_key
            self.base_url = base_url or env_llm.base_url
            self.model = model or env_llm.model
            self.api_version = api_version or getattr(env_llm, "api_version", None)
            self.binding = binding or getattr(env_llm, "binding", "openai")
        except Exception:
            self.api_key = api_key
            self.base_url = base_url
            self.model = model
            self.api_version = api_version
            self.binding = binding or "openai"

        # Get Agent-specific configuration (if config provided)
        self.agent_config = self.config.get("agents", {}).get(agent_name, {})
        llm_cfg = self.config.get("llm", {})
        # Ensure llm_config is always a dict (handle case where LLMConfig object is passed)
        if hasattr(llm_cfg, "__dataclass_fields__"):
            from dataclasses import asdict

            self.llm_config = asdict(llm_cfg)
        else:
            self.llm_config = llm_cfg if isinstance(llm_cfg, dict) else {}

        # Agent status
        self.enabled = self.agent_config.get("enabled", True)

        # Token tracker (external instance, optional)
        self.token_tracker = token_tracker

        # Initialize logger
        logger_name = f"{module_name.capitalize()}.{agent_name}"
        self.logger = logging.getLogger(f"deeptutor.{logger_name}")

        # Load prompts using unified PromptManager
        try:
            self.prompts = get_prompt_manager().load_prompts(
                module_name=module_name,
                agent_name=agent_name,
                language=language,
            )
            if self.prompts:
                self.logger.debug(f"Prompts loaded: {agent_name} ({language})")
        except Exception as e:
            self.prompts = None
            self.logger.warning(f"Failed to load prompts for {agent_name}: {e}")

    # -------------------------------------------------------------------------
    # Model and Parameter Getters
    # -------------------------------------------------------------------------

    def get_model(self) -> str:
        """
        Get model name.

        Priority: agent_config > llm_config > self.model > environment variable

        Returns:
            Model name

        Raises:
            ValueError: If model is not configured
        """
        # 1. Try agent-specific config
        if self.agent_config.get("model"):
            return self.agent_config["model"]

        # 2. Try general LLM config
        if self.llm_config.get("model"):
            return self.llm_config["model"]

        # 3. Use instance model
        if self.model:
            return self.model

        raise ValueError(
            f"Model not configured for agent {self.agent_name}. "
            "Please activate a model in Settings > Language models."
        )

    def get_temperature(self) -> float:
        """
        Get temperature parameter from unified config (agents.yaml).

        Returns:
            Temperature value
        """
        return self._agent_params["temperature"]

    def get_max_tokens(self) -> int:
        """
        Get maximum token count from unified config (agents.yaml).

        Returns:
            Maximum token count
        """
        return self._agent_params["max_tokens"]

    def get_max_retries(self) -> int:
        """
        Get maximum retry count.

        Returns:
            Retry count
        """
        return self.agent_config.get("max_retries", settings.retry.max_retries)

    def refresh_config(self) -> None:
        """
        Refresh LLM configuration from the current active settings.

        This method reloads the LLM configuration from the unified config service,
        allowing agents to pick up configuration changes made by users in Settings
        without needing to restart the server or recreate the agent instance.

        Call this method before processing requests if you want to ensure
        the agent uses the latest user-configured LLM settings.
        """
        try:
            llm_config = get_llm_config()
            self.api_key = llm_config.api_key
            self.base_url = llm_config.base_url
            self.model = llm_config.model
            self.api_version = getattr(llm_config, "api_version", None)
            self.binding = getattr(llm_config, "binding", "openai")
            self.logger.debug(
                f"Config refreshed: model={self.model}, base_url={self.base_url[:30]}..."
                if self.base_url
                else f"Config refreshed: model={self.model}"
            )
        except Exception as e:
            self.logger.warning(f"Failed to refresh config: {e}")

    def set_trace_callback(self, callback: TraceCallback | None) -> None:
        """Register a trace callback that receives structured LLM call events."""
        self._trace_callback = callback

    async def _emit_trace_event(self, payload: dict[str, Any]) -> None:
        callback = self._trace_callback
        if callback is None:
            return
        try:
            result = callback(payload)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            self.logger.debug(f"Trace callback failed: {exc}")

    # -------------------------------------------------------------------------
    # Token Tracking
    # -------------------------------------------------------------------------

    @classmethod
    def get_stats(cls, module_name: str) -> LLMStats:
        """
        Get or create shared LLMStats tracker for a module.

        Args:
            module_name: Module name

        Returns:
            LLMStats instance
        """
        if module_name not in cls._shared_stats:
            cls._shared_stats[module_name] = LLMStats(module_name=module_name.capitalize())
        return cls._shared_stats[module_name]

    def _track_tokens(
        self,
        model: str,
        system_prompt: str,
        user_prompt: str,
        response: str,
        stage: str | None = None,
    ):
        """
        Track token usage using available tracker.

        Supports:
        1. External TokenTracker (if self.token_tracker is set)
        2. Shared LLMStats (always available)

        Args:
            model: Model name
            system_prompt: System prompt
            user_prompt: User prompt
            response: LLM response
            stage: Stage name (optional)
        """
        stage_label = stage or self.agent_name

        # 1. Use external TokenTracker if provided
        if self.token_tracker:
            try:
                self.token_tracker.add_usage(
                    agent_name=self.agent_name,
                    stage=stage_label,
                    model=model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response_text=response,
                )
            except Exception:
                pass  # Don't let tracking errors affect main flow

        # 2. Always use shared LLMStats
        stats = self.get_stats(self.module_name)
        stats.add_call(
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response=response,
        )

    # -------------------------------------------------------------------------
    # LLM Call Interface
    # -------------------------------------------------------------------------

    async def stream_llm(
        self,
        user_prompt: str,
        system_prompt: str,
        messages: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        model: str | None = None,
        response_format: dict[str, Any] | None = None,
        stage: str | None = None,
        attachments: list[Any] | None = None,
        trace_meta: dict[str, Any] | None = None,
        reasoning_effort: str | None = None,
        tools: list[dict[str, Any]] | None = None,
        outcome: StreamOutcome | None = None,
        language_directive: bool = True,
    ) -> AsyncGenerator[str, None]:
        """
        Unified interface for streaming LLM responses.

        Uses the LLM factory to route calls to the appropriate provider
        (cloud or local) based on configuration.

        Args:
            user_prompt: User prompt (ignored if messages provided)
            system_prompt: System prompt (ignored if messages provided)
            messages: Pre-built messages array (optional, overrides prompt/system_prompt)
            temperature: Temperature parameter (optional, uses config by default)
            max_tokens: Maximum tokens (optional, uses config by default)
            model: Model name (optional, uses config by default)
            response_format: JSON schema for structured output (optional)
            stage: Stage marker for logging
            attachments: Image/file attachments for multimodal input (optional)
            reasoning_effort: Override the model's thinking level for this one
                call.
            outcome: Filled in with the provider's terminal reason and usage
                when the stream ends. An agent that parses the streamed text
                needs it to tell a complete response from one the provider cut
                off at ``max_tokens`` (#1545).

        Yields:
            Response chunks as strings
        """
        model = model or self.get_model()
        temperature = temperature if temperature is not None else self.get_temperature()
        max_tokens = max_tokens if max_tokens is not None else self.get_max_tokens()
        max_retries = self.get_max_retries()

        # Build kwargs
        kwargs = {
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools

        # Handle token limit for newer OpenAI models
        if max_tokens:
            kwargs.update(get_token_limit_kwargs(model, max_tokens))

        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort

        # Handle response_format with capability check
        if response_format:
            try:
                config = get_llm_config()
                binding = getattr(config, "binding", None) or "openai"
            except Exception:
                binding = "openai"

            if supports_response_format(binding, model):
                kwargs["response_format"] = response_format
            else:
                self.logger.debug(f"response_format not supported for {binding}/{model}, skipping")

        if language_directive:
            system_prompt, messages = self._apply_language_directive(system_prompt, messages)

        # Inject image attachments into messages when provided
        if attachments:
            if not messages:
                messages = [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
            mm_result = prepare_multimodal_messages(
                messages, attachments, binding=self.binding, model=model
            )
            messages = mm_result.messages

        # Log input
        stage_label = stage or self.agent_name
        trace_payload_base = {
            "event": "llm_call",
            "state": "running",
            "agent_name": self.agent_name,
            "stage": stage_label,
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "streaming": True,
            **(trace_meta or {}),
        }
        await self._emit_trace_event(trace_payload_base)
        self.logger.debug(
            "LLM stream input %s:%s model=%s system_chars=%d user_chars=%d",
            self.agent_name,
            stage_label,
            model,
            len(system_prompt),
            len(user_prompt),
        )

        # Track start time
        start_time = time.time()
        full_response = ""

        try:
            # Stream via factory (routes to cloud or local provider)
            async for chunk in llm_stream(
                prompt=user_prompt,
                system_prompt=system_prompt,
                model=model,
                api_key=self.api_key,
                base_url=self.base_url,
                api_version=self.api_version,
                binding=self.binding,
                messages=messages,
                max_retries=max_retries,
                outcome=outcome,
                **kwargs,
            ):
                full_response += chunk
                await self._emit_trace_event(
                    {
                        **trace_payload_base,
                        "state": "streaming",
                        "chunk": chunk,
                    }
                )
                yield chunk

            # Track token usage after streaming completes
            self._track_tokens(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response=full_response,
                stage=stage_label,
            )

            # Log output
            call_duration = time.time() - start_time
            await self._emit_trace_event(
                {
                    **trace_payload_base,
                    "state": "complete",
                    "response": full_response,
                    "duration": call_duration,
                }
            )
            self.logger.debug(
                "LLM stream output %s:%s chars=%d duration=%.2fs",
                self.agent_name,
                stage_label,
                len(full_response),
                call_duration,
            )

        except Exception as e:
            await self._emit_trace_event(
                {
                    **trace_payload_base,
                    "state": "error",
                    "response": error_text(e),
                }
            )
            self.logger.error(f"LLM streaming failed: {e}")
            raise

    # -------------------------------------------------------------------------
    # Prompt Helpers
    # -------------------------------------------------------------------------

    def with_language_directive(
        self,
        system_prompt: str | None,
        *,
        allow_user_override: bool = False,
    ) -> str:
        """Append the configured output language directive to a system prompt."""
        return append_language_directive(
            system_prompt,
            self.language,
            allow_user_override=allow_user_override,
        )

    def _apply_language_directive(
        self,
        system_prompt: str,
        messages: list[dict[str, Any]] | None,
    ) -> tuple[str, list[dict[str, Any]] | None]:
        """Ensure the active language directive is present in system_prompt or messages."""
        directive = language_directive(self.language).strip()
        if messages is None:
            if directive and directive in (system_prompt or ""):
                return system_prompt, None
            return self.with_language_directive(system_prompt), None

        updated_messages = list(messages)
        for idx, msg in enumerate(updated_messages):
            if not isinstance(msg, dict) or msg.get("role") != "system":
                continue
            content = msg.get("content")
            if isinstance(content, str):
                if directive and directive in content:
                    return system_prompt, updated_messages
                updated_msg = dict(msg)
                updated_msg["content"] = self.with_language_directive(content)
                updated_messages[idx] = updated_msg
                return system_prompt, updated_messages
            if isinstance(content, list):
                text_joined = "\n".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                )
                if directive and directive in text_joined:
                    return system_prompt, updated_messages
                updated_msg = dict(msg)
                updated_msg["content"] = [*content, {"type": "text", "text": directive}]
                updated_messages[idx] = updated_msg
                return system_prompt, updated_messages
            return system_prompt, updated_messages

        updated_messages.insert(0, {"role": "system", "content": self.with_language_directive("")})
        return system_prompt, updated_messages

    # -------------------------------------------------------------------------
    # Abstract Method
    # -------------------------------------------------------------------------

    @abstractmethod
    async def process(self, *args, **kwargs) -> Any:
        """
        Main processing logic of Agent (must be implemented by subclasses).

        Returns:
            Processing result
        """

    # -------------------------------------------------------------------------
    # String Representation
    # -------------------------------------------------------------------------

    def __repr__(self) -> str:
        """String representation of Agent."""
        return (
            f"{self.__class__.__name__}("
            f"module={self.module_name}, "
            f"name={self.agent_name}, "
            f"enabled={self.enabled})"
        )


__all__ = ["BaseAgent"]
