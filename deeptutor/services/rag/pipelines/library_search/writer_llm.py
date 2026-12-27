"""Library-search query writer, bound to DeepTutor's task model slot."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from typing import Any

from deeptutor.services.llm.exceptions import LLMError, LLMTimeoutError


class WriterLLMError(RuntimeError):
    """A query-writer LLM failure with credential-safe details."""


class DeepSeekResponsesClient:
    """Query writer backed by the task model, with the old call as its fallback.

    The historical name is kept because probes and the retrieval regression harness pin this class.
    An unconfigured task slot falls back to what this writer always did: ``fallback="deepseek"``
    posts the constructor's model and key to the DeepSeek endpoint, while ``fallback="deeptutor"``
    runs on the app's main model configuration. Either way existing deployments keep their previous
    writer without a settings migration.
    """

    def __init__(
        self,
        api_key: str = "",
        *,
        base_url: str = "https://api.deepseek.com",
        model: str = "deepseek-flash",
        reasoning_effort: str = "none",
        timeout: float = 20.0,
        fallback: str = "deepseek",
    ) -> None:
        self._api_key = str(api_key)
        self.base_url = str(base_url or "https://api.deepseek.com").rstrip("/")
        self.model = str(model or "deepseek-flash")
        self.reasoning_effort = str(reasoning_effort or "none")
        self.timeout = float(timeout)
        self.fallback = "deeptutor" if str(fallback or "").strip().lower() == "deeptutor" else "deepseek"

    def _safe_message(self, message: Any, *extra_secrets: str) -> str:
        text = str(message)
        for secret in (self._api_key, *extra_secrets):
            if secret:
                text = text.replace(secret, "[redacted]")
        return text

    def _error(self, message: Any, *extra_secrets: str) -> WriterLLMError:
        return WriterLLMError(self._safe_message(message, *extra_secrets))

    @staticmethod
    def _usage(payload: Any) -> dict[str, Any]:
        """Normalize provider usage; missing values stay ``None`` and cost stays unpriced."""
        usage = payload if isinstance(payload, dict) else {}

        def token(key: str, alias: str) -> int | None:
            value = usage.get(key, usage.get(alias))
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            return max(0, int(value))

        return {
            "input_tokens": token("prompt_tokens", "input_tokens"),
            "output_tokens": token("completion_tokens", "output_tokens"),
            "cost": None,
        }

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        """Return response text or raise a redacted ``WriterLLMError``."""
        text, _usage = await self.complete_with_usage(prompt, **kwargs)
        return text

    async def complete_with_usage(
        self, prompt: str, **kwargs: Any
    ) -> tuple[str, dict[str, Any]]:
        """Return ``(text, usage)`` from the task model slot or the configured fallback."""
        from deeptutor.services.llm import complete
        from deeptutor.services.model_selection.tasks import TaskKind, task_llm_scope

        usage: dict[str, Any] = {}
        max_tokens = int(kwargs.pop("max_output_tokens", 300))
        kwargs.pop("max_tokens", None)
        # The Responses call left temperature at its API default (1.0).
        temperature = float(kwargs.pop("temperature", 1.0))
        requested_model = str(kwargs.pop("model", "") or "").strip()
        system_prompt = str(kwargs.pop("system_prompt", "") or "").strip()
        reasoning_effort = str(
            kwargs.pop("reasoning_effort", self.reasoning_effort)
        )
        call_kwargs: dict[str, Any] = {
            **kwargs,
            "timeout": self.timeout,
            "usage_sink": usage,
        }
        scoped_keys: tuple[str, ...] = ()
        try:
            with task_llm_scope(TaskKind.RETRIEVAL_QUERY_WRITER) as scoped:
                if scoped is not None:
                    selected_key = getattr(scoped, "api_key", "")
                    candidates = (
                        (selected_key,)
                        if isinstance(selected_key, str)
                        else tuple(str(key) for key in selected_key or ())
                    )
                    scoped_keys = tuple(key for key in candidates if key)
                if scoped is None and self.fallback == "deeptutor":
                    # This mode always ran on the app's main model, including its reasoning level.
                    # Keep LLMClient.complete(prompt) semantics: the factory's default system
                    # prompt and retry policy, so an upgrade does not silently change the call.
                    if requested_model:
                        call_kwargs["model"] = requested_model
                    if system_prompt:
                        call_kwargs["system_prompt"] = system_prompt
                    text = await complete(prompt=str(prompt), **call_kwargs)
                else:
                    messages: list[dict[str, str]] = []
                    if system_prompt:
                        messages.append({"role": "system", "content": system_prompt})
                    messages.append({"role": "user", "content": str(prompt)})
                    call_kwargs.update(
                        system_prompt="",
                        messages=messages,
                        max_tokens=max_tokens,
                        temperature=temperature,
                        # One physical request per proposal, as the Responses client made.
                        max_retries=0,
                    )
                    if scoped is None:
                        call_kwargs["reasoning_effort"] = reasoning_effort
                        if not self._api_key:
                            raise self._error("Query writer is not configured")
                        call_kwargs.update(
                            model=requested_model or self.model,
                            api_key=self._api_key,
                            base_url=self.base_url,
                            binding="deepseek",
                        )
                    text = await complete(prompt="", **call_kwargs)
        except WriterLLMError:
            raise
        except LLMTimeoutError:
            raise self._error("Query writer timed out", *scoped_keys) from None
        except (asyncio.TimeoutError, TimeoutError):
            raise self._error("Query writer timed out", *scoped_keys) from None
        except LLMError as exc:
            raise self._error(f"Query writer failed: {exc}", *scoped_keys) from None
        except Exception as exc:  # noqa: BLE001 - every provider failure keeps its redacted wording
            raise self._error(f"Query writer failed: {exc}", *scoped_keys) from None
        if not text.strip():
            raise self._error("Query writer response contained no text")
        return text.strip(), self._usage(usage)


__all__ = ["DeepSeekResponsesClient", "WriterLLMError"]
