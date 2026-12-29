"""Scan and regression tests for automatic language directive enforcement."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents.base_agent import BaseAgent
from deeptutor.services.prompt.language import language_directive


class TestLanguageDirectiveEnforcement:
    """Verify BaseAgent and direct-LLM user-facing callers enforce language directives."""

    SUBCLASS_MODULES = ("deeptutor.services.session.context_builder",)

    EXPECTED_SUBCLASSES = {
        "deeptutor.services.session.context_builder._ContextSummaryAgent",
    }

    LANGUAGE_DIRECTIVE_OPT_OUT_WHITELIST = {}

    @classmethod
    def _collect_subclasses(cls, root: type) -> set[type]:
        found: set[type] = set()
        for sub in root.__subclasses__():
            found.add(sub)
            found.update(cls._collect_subclasses(sub))
        return found

    @staticmethod
    def _patch_agent_env(monkeypatch: pytest.MonkeyPatch) -> None:
        fake_llm_cfg = SimpleNamespace(
            api_key="test-key",
            base_url="https://example.invalid/v1",
            model="test-model",
            api_version=None,
            binding="custom",
            extra_headers={},
        )
        monkeypatch.setattr(
            "deeptutor.agents.base_agent.get_agent_params",
            lambda _module: {"temperature": 0.2, "max_tokens": 1024},
        )
        monkeypatch.setattr(
            "deeptutor.agents.base_agent.get_llm_config",
            lambda: fake_llm_cfg,
        )

    @pytest.mark.asyncio
    async def test_all_base_agent_subclasses_inject_zh_directive(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for modname in self.SUBCLASS_MODULES:
            importlib.import_module(modname)

        discovered = {
            sub
            for sub in self._collect_subclasses(BaseAgent)
            if sub.__module__.startswith("deeptutor.")
        }
        discovered_names = {f"{c.__module__}.{c.__qualname__}" for c in discovered}
        assert discovered_names == self.EXPECTED_SUBCLASSES

        self._patch_agent_env(monkeypatch)
        zh_directive = language_directive("zh").strip()

        captured_stream: list[dict[str, Any]] = []

        async def _fake_stream(**kwargs: Any):
            captured_stream.append(kwargs)
            yield "ok"

        monkeypatch.setattr("deeptutor.agents.base_agent.llm_stream", _fake_stream)

        for cls in sorted(discovered, key=lambda c: f"{c.__module__}.{c.__qualname__}"):
            # Construct a minimal instance bound to BaseAgent.__init__ so
            # subclass-specific __init__ args do not block scanning every class.
            instance = cls.__new__(cls)
            BaseAgent.__init__(
                instance,
                module_name="chat",
                agent_name="scan_agent",
                model="test-model",
                language="zh",
            )

            captured_stream.clear()

            chunks = [c async for c in instance.stream_llm("user msg", "Base system prompt.")]
            assert chunks == ["ok"]
            sys_sent = captured_stream[0]["system_prompt"]
            assert zh_directive in sys_sent

            pre_directed = instance.with_language_directive("Base system prompt.")
            assert [c async for c in instance.stream_llm("user msg", pre_directed)] == ["ok"]
            assert captured_stream[1]["system_prompt"].count(zh_directive) == 1

            chunks = [
                c
                async for c in instance.stream_llm(
                    "",
                    "",
                    messages=[{"role": "user", "content": "hi"}],
                )
            ]
            assert chunks == ["ok"]
            sent_msgs = captured_stream[2]["messages"]
            assert sent_msgs[0]["role"] == "system"
            assert zh_directive in sent_msgs[0]["content"]

            assert [
                c
                async for c in instance.stream_llm(
                    "user msg", "Raw machine prompt.", language_directive=False
                )
            ] == ["ok"]
            assert captured_stream[3]["system_prompt"] == "Raw machine prompt."
