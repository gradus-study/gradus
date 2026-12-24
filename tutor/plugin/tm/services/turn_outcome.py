"""Delivery decisions and text-free outcome records for a teaching turn."""

from __future__ import annotations

from typing import Any


FAILURE_REPLIES = {
    "planning_failed": "这一轮没能规划好讲解，请稍后再问一次。",
    "turn_failed": "这一轮处理时出了问题，没能给出回答。请稍后再问一次。",
    "empty_message": "这条消息里没有文字，没法开始讲解。请写下你想问的问题，再发一次。",
    "empty_body": "这次没能生成讲解内容，请再发一次。",
    "writer_unavailable:timeout": "模型响应超时，这次没能完成讲解，请稍后再发一次。",
    "writer_unavailable:quota": "模型服务暂时不可用，这次没能完成讲解，请稍后再试。",
    "writer_unavailable:upstream": "模型服务暂时不可用，这次没能完成讲解，请稍后再试。",
}


def writer_failure_reason(error: Any) -> str:
    error = str(error or "").lower()
    if any(token in error for token in ("quota", "rate_limit", "rate limit", "http 429", "额度", "配额", "限流")):
        return "writer_unavailable:quota"
    if any(token in error for token in ("timeout", "timed out", "http 408", "http 504", "超时")):
        return "writer_unavailable:timeout"
    return "writer_unavailable:upstream"


async def record_failure(owner: Any, code: str, emitter: Any, *, reason: str = "", hard: Any = ()) -> None:
    """Log the failed turn and show the student the message for ``code``.

    ``code`` also reaches the app, which knows a fixed set of them; ``reason`` is what the logs
    count when the cause has no code of its own.
    """
    owner._turn_failure_reason = code
    reason = reason or code
    owner._log("warning", "turn_failure_count", reason=reason, count=1)
    owner._log("warning", "turn_outcome", outcome="blocked", reason=reason, hard=list(hard))
    await owner._stage(emitter, FAILURE_REPLIES[code], "output")


def retrieval_unavailable(owner: Any, contract: Any) -> tuple[list, str]:
    if isinstance(contract, dict):
        contract["_retrieval_error"] = "bridge_unconfigured"
    owner._log("warning", "retrieval_bridge_failed", error_code="bridge_unconfigured", sources=0)
    return [], "检索桥接未配置 → 凭自身知识讲解并注明"


async def delivery_status(owner: Any, verdict: dict, emitter: Any) -> None:
    if verdict.get("ok"):
        await owner._stage(emitter, "📤 内容校验通过，输出中…", "output")
    else:
        await owner._stage(emitter, "📤 正在输出讲解…", "output")
