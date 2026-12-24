"""JEV 判分器客户端：`state + questions{noul/choice/score} → answers`（SystemOne 家族，非 chat）。

原 `JudgeClient` 收拢为 `JevClient`；JEV 端点是 OpenRouter
`POST /api/alpha/decisions`，OpenAI SDK 不覆盖，继续用 httpx。**只有本文件可以构造 JEV 请求。**

全线走 Jev（决策分化比 Kev 大）。provider 表来自 registry 的
`systemone` 块（默认 jev）——换判定底座只需改 registry 的一个字符串。

优先级：`valves.systemone_*` 显式值 ＞ registry `systemone.providers[<provider>]` ＞ 内置默认。
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Optional, Tuple

import httpx

from .model_gateway import ModelGateway
from .registry import default_jev_model

log = logging.getLogger("teaching_manifold")

# 内置兜底 provider 表（registry 缺块/缺字段时用）。**只保留 jev**。
# model 留空，在构造客户端时才从 runtime/model_registry.json 读默认值，避免导入本模块就依赖该文件。
BUILTIN_PROVIDERS: Dict[str, Dict[str, str]] = {
    "jev": {
        "endpoint": "https://openrouter.ai/api/alpha/decisions",
        "model": "",
        "api_key_env": "OPENROUTER_API_KEY",
        "key_valve": "openrouter_api_key",
    },
}

DEFAULT_PROVIDER = "jev"
DEFAULT_TIMEOUT = 45.0   # Jev 走公网，比内网慢；从 20 提到 45
_CANCEL_POLL_SECONDS = 0.05


class JevClient:
    """TM 里唯一的 JEV 请求实现（全项目判分调用点都经它）。"""

    def __init__(
        self,
        registry_cfg: Optional[Dict[str, Any]] = None,
        valves: Any = None,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        cfg = dict(registry_cfg or {})
        self.default_provider = str(cfg.get("default_provider") or DEFAULT_PROVIDER).strip().lower()
        try:
            self.timeout_default = float(cfg.get("timeout") or DEFAULT_TIMEOUT)
        except Exception:  # noqa: BLE001
            self.timeout_default = DEFAULT_TIMEOUT
        providers: Dict[str, Dict[str, str]] = {k: dict(v) for k, v in BUILTIN_PROVIDERS.items()}
        for k, v in (cfg.get("providers") or {}).items():
            if not isinstance(v, dict):
                continue
            merged = dict(providers.get(str(k)) or {})
            merged.update({kk: vv for kk, vv in v.items() if vv not in (None, "")})
            providers[str(k)] = merged
        if not providers["jev"].get("model"):
            providers["jev"]["model"] = default_jev_model()
        if self.default_provider not in providers:
            log.warning("[judge] registry default_provider=%r 不在 providers 里 → 回落 %s",
                        self.default_provider, DEFAULT_PROVIDER)
            self.default_provider = DEFAULT_PROVIDER
        self.providers = providers
        self.valves = valves
        # 测试注入用；生产为 None。
        self._transport = transport

    # ── provider / 配置解析 ─────────────────────────────────────────────
    def resolve_provider(self, explicit: str = "") -> str:
        """显式 provider（valve）优先 → 否则 registry 的 default_provider。未知值回落默认。"""
        prov = str(explicit or "").strip().lower() or self.default_provider
        if prov not in self.providers:
            log.warning("[judge] 未知 provider=%r → 回落 %s", prov, self.default_provider)
            prov = self.default_provider
        return prov

    def cfg(self, explicit: str = "") -> Tuple[str, str, str, str]:
        """→ `(provider, endpoint, key, model)`。valves 显式值优先，留空取 provider 表。"""
        v = self.valves
        valve_prov = getattr(v, "systemone_provider", "") if v is not None else ""
        prov = self.resolve_provider(explicit or valve_prov)
        d = self.providers[prov]
        ep = (getattr(v, "systemone_endpoint", "") if v is not None else "") or d.get("endpoint", "")
        model = (getattr(v, "systemone_model", "") if v is not None else "") or d.get("model", "")
        key = ((getattr(v, "systemone_api_key", "") if v is not None else "")
               or (getattr(v, d.get("key_valve", ""), "") if (v is not None and d.get("key_valve")) else "")
               or os.environ.get(d.get("api_key_env", ""), "")
               or d.get("api_key_fallback", ""))
        return prov, ep, key, model

    def timeout_of(self, timeout: float = 0.0) -> float:
        return float(timeout or getattr(self.valves, "systemone_timeout", 0.0)
                     or self.timeout_default)

    @staticmethod
    def _is_cancelled(cancel_event: Any = None) -> bool:
        """Read the owning turn's cancellation marker without requiring asyncio."""
        if cancel_event is None:
            return False
        try:
            if callable(cancel_event):
                cancelled = cancel_event()
            elif hasattr(cancel_event, "is_set"):
                cancelled = cancel_event.is_set()
            elif hasattr(cancel_event, "isSet"):
                cancelled = cancel_event.isSet()
            else:
                cancelled = bool(cancel_event)
            return bool(cancelled)
        except Exception as exc:  # noqa: BLE001
            log.warning("[judge] 取消标记读取失败，按未取消继续：%s", exc)
            return False

    @classmethod
    def _sleep_unless_cancelled(cls, seconds: float,
                                cancel_event: Any = None) -> bool:
        """Sleep for the existing retry delay, returning False once cancelled."""
        if cancel_event is None:
            time.sleep(seconds)
            return True
        deadline = time.monotonic() + seconds
        while True:
            if cls._is_cancelled(cancel_event):
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(_CANCEL_POLL_SECONDS, remaining))

    @classmethod
    def _backoff_with(cls, seconds: float, cancel_event: Any, deadline: Optional[float]) -> bool:
        if deadline is not None and time.monotonic() + seconds >= deadline:
            return False      # 睡完也没有预算再发一次 → 放弃
        return cls._sleep_unless_cancelled(seconds, cancel_event)

    # ── 调用 ────────────────────────────────────────────────────────────
    @staticmethod
    def _log_retry(attempt: int, err_class: str) -> None:
        """每次重试一条日志：第几次尝试失败、错误类别（不含请求内容与 key）。"""
        log.info("[judge] retry attempt=%d err=%s", attempt + 1, err_class)

    def _post(self, endpoint: str, key: str, body: Dict[str, Any], timeout: float) -> httpx.Response:
        with httpx.Client(
            transport=self._transport,
            timeout=timeout,
            follow_redirects=True,
        ) as client:
            return client.post(
                endpoint,
                json=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
            )

    def score(self, state: str, questions: Dict[str, Any],
              timeout: float = 0.0,
              cancel_event: Any = None,
              deadline: Optional[float] = None,
              max_state: int = 4000, *, private_errors: bool = False,
              propagate_exceptions: tuple[type[Exception], ...] = ()) -> Optional[Dict[str, Any]]:
        """单次判分调用。`max_state`：正文截断上限（默认 4000）。失败**降级返回 None**。

        限流重试：公网端点 429/5xx 与 HTTP 200 + `rate limit` 文本都退避重试（最多 4 次）。

        `cancel_event` 可传本轮 asyncio/threading Event 或返回 bool 的回调；每次发请求前及
        退避期间检查。取消后返回 None，不再发起新请求。在途 httpx 请求无法强制断开。
        `deadline`（可选，`time.monotonic()` 时刻）：总预算。每次请求的超时被截到剩余预算，
        剩余 ≤ 0 或退避睡不完时返回 None，不再发起新请求。
        """
        if self._is_cancelled(cancel_event):
            log.info("[judge] 本轮已取消 → 停止判分请求")
            return None
        prov, ep, key, model = self.cfg()
        if not key:
            log.warning("[judge] 无 key（provider=%s）→ 跳过", prov)
            return None
        if not ep:
            log.warning("[judge] 无 endpoint（provider=%s）→ 跳过", prov)
            return None
        body = {"model": model, "state": (state or "")[:4000], "questions": questions}
        if max_state != 4000:   # 默认 4000 不变；仅显式放宽的调用方（coverage_jev）走这里
            body["state"] = (state or "")[:max_state]
        to_base = self.timeout_of(timeout)
        to = to_base
        for attempt in range(4):
            if self._is_cancelled(cancel_event):
                log.info("[judge] 本轮已取消 → 停止判分请求")
                return None
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.05:
                    log.info("[judge] 超出总预算 → 停止判分请求")
                    return None
                to = min(to_base, remaining)
            try:
                if self._is_cancelled(cancel_event):
                    log.info("[judge] 本轮已取消 → 停止判分请求")
                    return None
                response = self._post(ep, key, body, to)
                code = response.status_code
                if code in (429, 500, 502, 503, 504):
                    self._log_retry(attempt, f"HTTP{code}")
                    if not self._backoff_with(6 * (attempt + 1), cancel_event, deadline):
                        return None
                    continue
                if code >= 400:
                    reason = "request_failed" if private_errors else ModelGateway._redact_secret(response.text, key)[:200]
                    log.warning("[judge] HTTP %s：%s", code, reason)
                    return None
                d = response.json()
                if isinstance(d, dict) and "answers" in d:
                    return d
                blob = ModelGateway._redact_secret(str(d), key)[:200]
                if "rate limit" in blob.lower():
                    self._log_retry(attempt, "RateLimited200")
                    if not self._backoff_with(6 * (attempt + 1), cancel_event, deadline):
                        return None
                    continue
                log.warning("[judge] 返回异常结构：%s", "response_invalid" if private_errors else blob)
                return None
            except propagate_exceptions:
                raise
            except Exception as e:  # noqa: BLE001
                if attempt < 3:
                    self._log_retry(attempt, type(e).__name__)
                    if not self._backoff_with(3 * (attempt + 1), cancel_event, deadline):
                        return None
                    continue
                log.warning("[judge] 调用失败：%s", "request_failed" if private_errors else e)
                return None
        return None
