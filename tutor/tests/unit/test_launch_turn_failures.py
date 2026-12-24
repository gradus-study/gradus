"""The text a student sees when the pipeline fails carries no exception text."""

from __future__ import annotations

import asyncio

import pytest

import teaching_pipe


def test_d_pipeline_error_text_has_no_exception_class_or_text() -> None:
    text = teaching_pipe.Pipe.pipeline_error_reply(RuntimeError("upstream said ZQ-SECRET"))
    assert text.lstrip().startswith("[管道异常]")
    assert text.endswith(teaching_pipe.Pipe.PIPELINE_ERROR_REPLY)
    assert "ZQ-SECRET" not in text and "RuntimeError" not in text


def test_d_pipe_exception_yields_fixed_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    pipe = teaching_pipe.Pipe()

    async def boom_flow(self, *args, **kwargs):
        raise RuntimeError("输出一直不符合契约 ZQ-SECRET")
        yield  # pragma: no cover

    monkeypatch.setattr(teaching_pipe.Pipe, "_flow", boom_flow)
    body = {"model": "stub", "messages": [{"role": "user", "content": "hi"}]}
    meta = {}

    async def drain() -> list:
        return [c async for c in pipe.pipe(body, {"id": "u1"}, meta)]

    loop = asyncio.new_event_loop()
    try:
        chunks = loop.run_until_complete(drain())
    finally:
        loop.close()
    joined = "".join(str(c) for c in chunks)
    assert joined.strip() == "[管道异常] " + teaching_pipe.Pipe.PIPELINE_ERROR_REPLY
