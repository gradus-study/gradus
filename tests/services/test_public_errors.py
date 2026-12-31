"""What a person reads when a model call or the program itself fails."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import re

import httpx
import openai
import pytest

from deeptutor.adapters.tm_service.errors import TmServiceError
from deeptutor.core.capability_protocol import CapabilityPrerequisiteError
from deeptutor.services.llm.error_mapping import map_error
from deeptutor.services.llm.exceptions import (
    LLMAPIError,
    LLMConfigError,
    LLMError,
    LLMModelNotFoundError,
    LLMProviderError,
    LLMProviderTransportError,
    LLMReasoningBudgetExhausted,
    LLMTimeoutError,
)
from deeptutor.services.model_selection.granted import LLMNotGranted
from deeptutor.services.public_errors import error_text, stored_error_text
from deeptutor.services.session.workspace_models import WorkspaceError

_ADDRESS = "http://10.0.0.7:8080/v1"
_REQUEST = httpx.Request("POST", _ADDRESS)
_REFERENCE = re.compile(r"（编号：[0-9a-f]{8}）$")


def _status(status: int, message: str = "upstream says no") -> openai.APIStatusError:
    return openai.APIStatusError(
        f"{message} {_ADDRESS}", response=httpx.Response(status, request=_REQUEST), body=None
    )


def _caused(error: Exception, cause: Exception) -> Exception:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (LLMConfigError("No effective LLM endpoint"), "还没有配置好可用的模型，请联系管理员。"),
        (_status(401), "模型服务拒绝了访问，请换一个模型，或联系管理员。"),
        (_status(403), "模型服务拒绝了访问，请换一个模型，或联系管理员。"),
        (_status(402), "模型服务的额度已用完，请换一个模型，或联系管理员。"),
        (
            _status(429, "insufficient_quota"),
            "模型服务的额度已用完，请换一个模型，或联系管理员。",
        ),
        (_status(429), "模型服务正在限制请求频率，请稍后重试。"),
        (_status(404), "当前模型不可用，请换一个模型，或联系管理员。"),
        (
            _status(400, "context_length_exceeded"),
            "内容超出了模型能处理的长度，请缩短内容，或新建对话后重试。",
        ),
        (_status(503), "无法连接模型服务，请重试。"),
        (openai.APITimeoutError(_REQUEST), "响应超时，请稍后重试。"),
        (LLMTimeoutError(), "响应超时，请稍后重试。"),
        (openai.APIConnectionError(request=_REQUEST), "无法连接模型服务，请重试。"),
        (LLMProviderTransportError(f"refused {_ADDRESS}"), "无法连接模型服务，请重试。"),
        (
            LLMProviderTransportError(f"reset {_ADDRESS}", partial_response=True),
            "模型服务中断了本次回答，请重试。",
        ),
        # Providers that answer with text instead of raising.
        (
            LLMProviderError("Error: {'message': 'Incorrect API key provided: sk-1'}"),
            "模型服务拒绝了访问，请换一个模型，或联系管理员。",
        ),
        (
            LLMProviderError("Error: {'error': 'Insufficient Balance', 'status': 402}"),
            "模型服务的额度已用完，请换一个模型，或联系管理员。",
        ),
        # The loop reports a spent retry as a connection failure.
        (
            _caused(LLMProviderTransportError("Unable to reach"), _status(429)),
            "模型服务正在限制请求频率，请稍后重试。",
        ),
        (
            TmServiceError(
                "pipeline_error", f"RateLimitError: HTTP 429 {_ADDRESS}", foreign_detail=True
            ),
            "模型服务正在限制请求频率，请稍后重试。",
        ),
    ],
)
def test_a_model_failure_is_named_by_kind(error: Exception, shown: str) -> None:
    assert error_text(error, language="zh") == shown


@pytest.mark.parametrize("error", [_status(400), LLMAPIError(f"weird {_ADDRESS}")])
def test_an_unrecognised_model_failure_gets_a_reference(error: Exception) -> None:
    shown = error_text(error, language="zh")
    assert shown.startswith("模型服务返回了错误")
    assert _REFERENCE.search(shown)
    assert "10.0.0.7" not in shown


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError(f"cannot open /srv/data via {_ADDRESS}"),
        OSError(28, "Disk quota exceeded", "/srv/data/x"),
        ValueError("HTTP 429 in a document"),
        TmServiceError("tm_service_auth", "HTTP 401: /srv/tm", foreign_detail=True),
        TmServiceError("pipeline_error", "KeyError: '/srv/tm'", foreign_detail=True),
    ],
)
def test_any_other_failure_gets_a_reference(error: Exception) -> None:
    shown = error_text(error, language="zh")
    assert shown.startswith("服务器出错了，请重试。")
    assert _REFERENCE.search(shown)
    assert error_text(error, language="zh") == shown  # one failure, one reference


@pytest.mark.parametrize(
    "error",
    [
        CapabilityPrerequisiteError("Choose a course first."),
        LLMReasoningBudgetExhausted("模型没有写出回答。"),
        LLMNotGranted(language="zh"),
        WorkspaceError("The selected workspace folder does not exist."),
    ],
)
def test_a_text_written_for_the_reader_stays(error: Exception) -> None:
    assert error_text(error, language="zh") == str(error)


@pytest.mark.parametrize(
    "error",
    [
        httpx.ConnectError(f"refused {_ADDRESS}", request=_REQUEST),
        ConnectionRefusedError(111, _ADDRESS),
        BrokenPipeError(32, "Broken pipe"),
        _caused(RuntimeError("retrieval failed"), httpx.ConnectError("x", request=_REQUEST)),
        TmServiceError("pipeline_error", "ConnectError: connection refused", foreign_detail=True),
    ],
)
def test_a_connection_failure_of_unknown_origin_does_not_blame_the_model(error) -> None:
    shown = error_text(error, language="zh")
    assert shown.startswith("连接失败，请重试。")
    assert _REFERENCE.search(shown)


@pytest.mark.parametrize(
    "cause", [openai.APIConnectionError(request=_REQUEST), LLMProviderTransportError("x")]
)
def test_a_wrapped_model_connection_failure_still_names_the_model(cause: Exception) -> None:
    error = _caused(RuntimeError("lesson failed"), cause)
    assert error_text(error, language="zh") == "无法连接模型服务，请重试。"


@pytest.mark.parametrize(
    ("detail", "shown"),
    [
        (
            "[管道异常] 这一轮没能规划好讲解，请稍后再问一次。",
            "这一轮没能规划好讲解，请稍后再问一次。",
        ),
        ("\n\n[管道异常] 请稍后再问一次。", "请稍后再问一次。"),
    ],
)
def test_the_lesson_services_own_notice_is_shown_without_its_marker(detail, shown) -> None:
    error = TmServiceError("pipeline_error", detail, foreign_detail=True)
    assert error_text(error, language="zh") == shown
    assert "[管道异常]" in str(error)  # the log keeps the marker


@pytest.mark.parametrize(
    "detail", ["TypeError: [管道异常] x", "[管道异常]", "[写作器暂不可用] HTTP 500 /srv"]
)
def test_other_lesson_details_stay_hidden(detail: str) -> None:
    error = TmServiceError("pipeline_error", detail, foreign_detail=True)
    assert _REFERENCE.search(error_text(error, language="zh"))


_FAILED = "这次回答没有完成，请重试。"


@pytest.mark.parametrize(
    ("text", "code", "shown"),
    [
        (f"cannot open /srv/data via {_ADDRESS}", "internal_error", _FAILED),
        ("[Errno 122] Disk quota exceeded: '/srv/data/x'", "internal_error", _FAILED),
        (f"Connection refused {_ADDRESS}", "", _FAILED),
        (f"tm-service tm_service_auth: HTTP 401: {_ADDRESS}", "tm_service_auth", _FAILED),
        ("tm-service pipeline_error: KeyError: '/srv/tm'", "pipeline_error", _FAILED),
        ("[p] HTTP 429 slow down", "internal_error", "模型服务正在限制请求频率，请稍后重试。"),
        (f"Unable to reach {_ADDRESS}", "provider_transport", "无法连接模型服务，请重试。"),
        ("", "internal_error", ""),
        ("tm-service empty_body: 请再发一次。", "empty_body", "请再发一次。"),
        ("tm-service tm_service_upstream: /srv/tm", "tm_service_upstream", _FAILED),
        ("tm-service new_failure: /srv/tm", "new_failure", _FAILED),
    ],
)
def test_a_stored_raw_text_is_replaced_by_its_kind(text: str, code: str, shown: str) -> None:
    assert stored_error_text(text, code, language="zh") == shown


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Worker lost during this turn", "worker_lost"),
        ("Server shutdown interrupted this turn", "server_shutdown"),
        ("Turn cancelled", ""),
        ("模型没有写出回答。", "reasoning_budget_exhausted"),
        ("这次没能生成讲解内容，请再发一次。", "empty_body"),
        ("模型响应超时，请稍后再发一次。", "writer_unavailable:timeout"),
        ("这一轮没能规划好讲解，请稍后再问一次。", "pipeline_error"),
        (str(LLMNotGranted()), "internal_error"),
    ],
)
def test_a_stored_text_known_to_be_ours_stays(text: str, code: str) -> None:
    assert stored_error_text(text, code, language="zh") == text


@pytest.mark.parametrize(
    ("code", "detail", "shown"),
    [
        ("tm_service_config", "missing X", "讲解服务暂时不能用，请联系管理员。"),
        ("tm_service_auth", "HTTP 401", "讲解服务暂时不能用，请联系管理员。"),
        ("tm_service_empty_response", "no content", "讲解服务没有返回内容，请重试。"),
        ("tm_service_protocol", "NDJSON event is not valid JSON", "讲解中断了，请重试。"),
        ("tm_service_rejected", "HTTP 422", "讲解中断了，请重试。"),
        ("tm_service_timeout", "timed out (ReadTimeout)", "讲解等待超时，请稍后重试。"),
        ("tm_service_transport", "failed (ConnectError)", "无法连接讲解服务，请稍后重试。"),
        ("tm_service_unavailable", "HTTP 503", "无法连接讲解服务，请稍后重试。"),
    ],
)
def test_a_failed_call_to_the_lesson_service_is_told_plainly(code, detail, shown) -> None:
    error = TmServiceError(code, detail)
    assert error_text(error, language="zh") == shown
    # Older versions stored the technical text.
    assert stored_error_text(str(error), code, language="zh") == shown
    assert stored_error_text(shown, code, language="en") == shown


@pytest.mark.parametrize("language", ["zh", "en", "ja"])
@pytest.mark.parametrize(
    "error", [_status(429), _status(400), OSError(1, "x"), ConnectionError("x")]
)
def test_what_is_stored_today_reads_the_same_later(error: Exception, language: str) -> None:
    shown = error_text(error, language=language)
    assert stored_error_text(shown, "internal_error") == shown


def test_provider_text_keeps_its_kind_through_error_mapping() -> None:
    assert isinstance(map_error(RuntimeError("Error: model_not_found")), LLMModelNotFoundError)
    plain = map_error(RuntimeError("something else"))
    assert type(plain) is LLMAPIError and isinstance(plain, LLMError)


@pytest.mark.asyncio
async def test_the_trace_of_a_failed_agent_call_names_its_kind(monkeypatch) -> None:
    from deeptutor.agents.base_agent import BaseAgent

    class Agent(BaseAgent):
        async def process(self, *args, **kwargs):
            raise NotImplementedError

    async def refuse(**kwargs):
        raise LLMAPIError(f"weird {_ADDRESS}")
        yield  # Make the provider stub an async generator, like the streaming boundary.

    monkeypatch.setattr("deeptutor.agents.base_agent.llm_stream", refuse)
    monkeypatch.setattr(
        "deeptutor.agents.base_agent.get_agent_params",
        lambda _module: {"temperature": 0.2, "max_tokens": 1024},
    )
    agent = Agent(module_name="chat", agent_name="summary", api_key="k", base_url="http://x/v1")
    updates: list[dict] = []

    async def trace(update: dict) -> None:
        updates.append(update)

    agent.set_trace_callback(trace)
    with pytest.raises(LLMAPIError):
        async for _ in agent.stream_llm(user_prompt="u", system_prompt="s", model="m"):
            pass
    assert updates[-1]["state"] == "error"
    assert "10.0.0.7" not in updates[-1]["response"] and updates[-1]["response"]
