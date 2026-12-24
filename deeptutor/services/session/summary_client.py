"""Scoped summarizer transport; the caller supplies summary policy and validation."""

from __future__ import annotations

from .context_builder import ContextBuilder


class SessionSummaryClient:
    """Reuse the active summary task client without exposing owner storage."""

    async def summarize(self, *, instruction, finalize, **kwargs):
        transport = ContextBuilder(None)
        transport._summary_instruction = lambda language: instruction
        transport._finalize_summary = finalize
        return await transport._summarize(**kwargs)
