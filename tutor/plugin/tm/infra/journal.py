"""结构化日志 + 轮转文本日志 + 每轮证据摘要。

从 `teaching_pipe.Pipe` 抽出的第一块 infra。**行为与抽取前逐字一致**：

- `tm.log`：JSONL，单文件 > `rotate_bytes`（默认 4 MB）时轮转一份 `.1`；
- 任何写失败**不再静默** —— 回落进程 logger；
- `kv` 中值为 `None` 的键丢弃；
- `evidence_digest()` 用显式二选一写法，避免 `or`/`+` 的优先级错误。

`runtime_dir` 可传 `str` 或**零参可调用对象**（选择后者是为了保持"构造后仍跟随 valves 变更"
的旧行为，见 `tests/test_silent_vis.py` 的 `new_pipe(tmp)`）。

`level` 原样存入结构化记录；序列化或落盘失败以 WARNING 记录原 code。
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable, Iterable
from typing import Any

log = logging.getLogger("teaching_manifold")

_ROTATE_BYTES = 4 * 1024 * 1024


class Journal:
    """结构化日志与轮转文本日志的落盘入口。"""

    def __init__(self, runtime_dir: str | Callable[[], str] = "",
                 rotate_bytes: int = _ROTATE_BYTES) -> None:
        self._runtime_dir = runtime_dir
        self.rotate_bytes = int(rotate_bytes or _ROTATE_BYTES)

    # ── 路径（惰性解析：构造后 runtime_dir 变了也要跟随）────────────────
    @property
    def runtime_dir(self) -> str:
        v = self._runtime_dir
        return str(v() if callable(v) else v) or ""

    @property
    def logs_dir(self) -> str:
        return os.path.join(self.runtime_dir, "logs")

    # ── 底层：轮转写 ───────────────────────────────────────────────────
    def _rot(self, path: str, line: str) -> None:
        try:
            if os.path.exists(path) and os.path.getsize(path) > self.rotate_bytes:
                os.replace(path, path + ".1")
        except Exception:  # noqa: BLE001, S110 - failed rotation must still allow an append
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(line if line.endswith("\n") else line + "\n")

    def _rot_safe(self, filename: str, line: str, *, on_err: str) -> bool:
        try:
            self._rot(os.path.join(self.logs_dir, filename), line)
            return True
        except Exception as e:  # noqa: BLE001
            try:
                if on_err == "warn":
                    log.warning("写 %s 失败：%s", filename, e)
                else:
                    log.error("写 %s 失败：%s", filename, e)
            except Exception:  # noqa: BLE001, S110 - logging failure must not recurse or break a turn
                pass
            return False

    # ── 对外 ──────────────────────────────────────────────────────────
    def append_rot(self, filename: str, line: str) -> None:
        """人类可读日志的落盘入口（tm_debug.log / evidence_digest.log / to_backfill.log）。

        统一走这里以获得**轮转 + 失败可见性**，替换掉历史上各处 `except: pass`。
        """
        self._rot_safe(filename, line, on_err="warn")

    def log(self, level: str, code: str, **kv: Any) -> None:
        """结构化日志：写 JSONL 到 `${runtime_dir}/logs/tm.log`；失败回落进程 logger。"""
        rec: dict[str, Any] = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                              "lvl": level, "code": code}
        for k, v in kv.items():
            if v is not None:
                rec[k] = v
        try:
            self._rot(os.path.join(self.logs_dir, "tm.log"),
                      json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except Exception as e:  # noqa: BLE001
            try:
                log.warning("[tm] %s %s (写 tm.log 失败：%s)", code, kv, e)
            except Exception:  # noqa: BLE001, S110 - logging failure must not recurse or break a turn
                pass

    # ── 证据摘要（每轮一行）────────────────────────────────────────────
    @staticmethod
    def evidence_digest(uid, course, topic, discipline, verdict, q, a) -> str:
        """修 `or`/`+` 优先级 bug：原式
        `"hard:" + join(hard)[:60] or "soft:" + ...` 因 `+` 优先级高于 `or`，
        hard 为空时左边是字面量 `"hard:"`（真值）→ 永远看不到 soft。
        现按 hard/soft 显式二选一。"""
        v = verdict or {}
        if v.get("ok"):
            cov = "pass"
        elif v.get("hard"):
            cov = "hard:" + "|".join(map(str, v.get("hard") or []))[:60]
        else:
            cov = "soft:" + "|".join(map(str, v.get("soft") or []))[:60]
        return (f"evd|u={uid[:8] if uid else '-'}|c={course}|t={topic}|disc={discipline}"
                f"|tier0={cov}")

    def append_digest_log(self, line: str) -> None:
        self.append_rot("evidence_digest.log", line)

    def seed_file(self, filename: str, header: Iterable[str] = ()) -> bool:
        """启动哨兵/表头之类的"先建文件"动作（失败可见）。"""
        return self._rot_safe(filename, "".join(
            (h if h.endswith("\n") else h + "\n") for h in header), on_err="error")
