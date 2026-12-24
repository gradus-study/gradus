from __future__ import annotations

from typing import Any

import pytest

from deeptutor.agents.research.pipeline import (
    ReportOutline,
    ReportSectionPlan,
    ResearchPipeline,
)
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.llm.config import LLMConfig


@pytest.mark.asyncio
async def test_research_pipeline_zh_report_headings_and_language_directive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "deeptutor.agents.research.pipeline.get_llm_config",
        lambda: LLMConfig(model="test-model", api_key="test-key"),
    )
    pipeline = ResearchPipeline(language="zh")

    captured_system_prompts: list[str] = []

    async def fake_stream_report_step(
        *,
        system_prompt: str,
        user_prompt: str,
        **kwargs: Any,
    ) -> str:
        messages = pipeline._build_system_user_messages(system_prompt, user_prompt)
        captured_system_prompts.append(str(messages[0]["content"]))
        return "## 1. 引言\n\n测试内容。"

    monkeypatch.setattr(pipeline, "_stream_report_step", fake_stream_report_step)

    outline = ReportOutline(
        title="测试报告",
        sections=[
            ReportSectionPlan(
                id="S1",
                title="核心机制",
                intent="分析核心机制",
                block_ids=("B1",),
            )
        ],
    )
    stream = StreamBus()

    await pipeline._write_intro(
        topic="测试主题",
        outline=outline,
        stream=stream,
        client=object(),
    )
    await pipeline._write_conclusion(
        topic="测试主题",
        outline=outline,
        section_bodies=["## 2. 核心机制\n\n正文。"],
        section_number=3,
        stream=stream,
        client=object(),
    )

    assert len(captured_system_prompts) == 2
    intro_sys, conclusion_sys = captured_system_prompts

    assert "请严格使用中文（简体）" in intro_sys
    assert '<the word for "Introduction" in 中文（简体）>' in intro_sys
    assert "1. Introduction" not in intro_sys
    assert 'title "Introduction"' not in intro_sys
    assert "in English" not in intro_sys

    assert "请严格使用中文（简体）" in conclusion_sys
    assert '<the word for "Conclusion" in 中文（简体）>' in conclusion_sys
    assert "3. Conclusion" not in conclusion_sys
    assert "in English" not in conclusion_sys

    assert pipeline._t("labels.report_intro_part", default="Introduction") == "引言"
    assert pipeline._t("labels.report_conclusion_part", default="Conclusion") == "结论"
    assert pipeline._t("labels.references_heading", default="References") == "参考资料"
