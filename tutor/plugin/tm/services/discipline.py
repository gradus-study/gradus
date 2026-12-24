"""学科判定（关键词 / Kev choice / 课程注册表 / 课程冻结分类）与学科串解析。

从 `teaching_pipe.Pipe` 抽出（OO 重构第十二刀）；Pipe 侧保留 6 个同名转发桩。

| 类 | 收编的方法（Pipe 侧保留同名转发桩） |
|---|---|
| `DisciplineResolver` | `_select_discipline` / `_kev_discipline` / `_course_discipline` / `_split_disc` |

**搬运自 `plugin/teaching_pipe.py`，逻辑零改动**；对 Pipe 的访问一律走 `self._p`
（回归**直接替换实例属性**打桩与直接调用，如 `pp._split_disc("medicine")`
（回归里直接替换实例属性打桩）—— 实例属性会遮蔽桩，抓成局部变量就拿不到补丁）。

本类不引用宿主模块全局名。

⚠ `split_disc` 在宿主里是 `@classmethod`：`cls` 指的是**本类**（不是 Pipe），而方法体里的
`cls.DISC_ALIASES` / `cls.DISC_SUBS` 逐字不改（等价性要求）⇒ 这两个**宿主类属性**在构造期
从持有者类镜像到本类（`_MIRRORED_CLASS_ATTRS`，见 `__init__`）；拿不到 = 大声 AttributeError，
不做静默回落。镜像只能落在构造期。

`log` 不在任何搬来的方法体里出现，本模块**不建** logger（`retriever.py` 那套
“自建同名 logger”是给直接用 `log` 的方法准备的）。
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from ..infra.prompt_registry import PromptRegistry


# Retrieval may widen before the teaching-discipline acceptance gate changes.
# 0.75 catches a tentative 0.65 winner; 0.10 also catches close alternatives.
# These are initial recall/cost heuristics, not calibrated probabilities.
RETRIEVAL_MIN_CONFIDENCE = 0.75
RETRIEVAL_MIN_MARGIN = 0.10
#: The classification runs before anything else of the turn, so the student waits for all of it,
#: retries included; after this the keyword fallback decides.
JUDGE_SECONDS = 4.0


def retrieval_scope(owner: Any) -> tuple[tuple["DisciplineVerdict", ...], str]:
    course = getattr(getattr(owner, "_course_src", None), "current", None)
    if course is not None and getattr(course, "bound", False) and course.books:
        return (), "course_books"
    verdict = getattr(owner, "_discipline_verdict", None)
    if verdict is not None and verdict.source == "course":
        return (), "course_discipline"
    ranked = getattr(getattr(owner, "_disc", None), "retrieval_candidates", ())
    if len(ranked) < 2:
        return (), "no_runner_up"
    first, second = ranked[:2]
    reasons = []
    if first.confidence < RETRIEVAL_MIN_CONFIDENCE:
        reasons.append("low_confidence")
    if first.confidence - second.confidence < RETRIEVAL_MIN_MARGIN:
        reasons.append("small_margin")
    return ((first, second), "+".join(reasons)) if reasons else ((), "confident")


@dataclass(frozen=True)
class DisciplineVerdict:
    """Per-turn discipline verdict shared by search and figures."""

    _PROPS = json.loads(
        (Path(__file__).resolve().parents[4] / "contracts/dt.retrieval_search.v5.json")
        .read_text(encoding="utf-8")
    )["$defs"]["DisciplineVerdict"]["properties"]
    VALID_MAIN = frozenset(_PROPS["main"]["enum"])
    VALID_SOURCE = frozenset(_PROPS["source"]["enum"])
    VALID_SUB = frozenset(_PROPS["sub"]["anyOf"][0]["enum"])
    ALIASES = {"medicine": "medical", "med": "medical", "医": "medical", "医学": "medical"}

    main: str
    source: str
    sub: Optional[str] = None
    confidence: Optional[float] = None

    def to_wire(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"main": self.main, "source": self.source}
        if self.main == "medical" and self.sub in self.VALID_SUB:
            out["sub"] = self.sub
        if self.confidence is not None:
            out["confidence"] = float(self.confidence)
        return out

    @classmethod
    def wire_of(cls, value: Any) -> Optional[Dict[str, Any]]:
        to_wire = getattr(value, "to_wire", None)
        if callable(to_wire):
            return dict(to_wire())
        return dict(value) if isinstance(value, Mapping) else None

    @staticmethod
    def _split(raw: str, aliases: Mapping[str, str], subs: Any) -> Tuple[str, str]:
        s = str(raw or "").strip().lower()
        if not s:
            return "", ""
        head, _, sub = s.partition(":")
        sub = sub.strip()
        return aliases.get(head.strip(), head.strip()), sub if sub in subs else ""

    @classmethod
    def normalize(
        cls, raw_discipline: str, *, source: str, sub: str = "", confidence: Optional[float] = None
    ) -> "DisciplineVerdict":
        head, raw_sub = cls._split(raw_discipline, cls.ALIASES, cls.VALID_SUB)
        main = head if head in cls.VALID_MAIN else "other"
        sub_val = str(sub or raw_sub).strip().lower()
        clean_sub = sub_val if main == "medical" and sub_val in cls.VALID_SUB else None
        clean_conf: Optional[float] = None
        if confidence is not None:
            try:
                val = float(confidence)
                clean_conf = min(1.0, max(0.0, val)) if math.isfinite(val) else None
            except (TypeError, ValueError):
                pass
        return cls(main, source if source in cls.VALID_SOURCE else "none", clean_sub, clean_conf)

    @classmethod
    def from_resolution(
        cls, discipline: str, disc_src: str, *, sub: str = "", confidence: Optional[float] = None
    ) -> "DisciplineVerdict":
        head, _ = cls._split(discipline, cls.ALIASES, cls.VALID_SUB)
        if head in ("", "neutral", "other"):
            return cls(main="other", source="none")
        src = "jev" if str(disc_src or "").startswith("Kev 分类") else "keyword"
        return cls.normalize(discipline, source=src, sub=sub, confidence=confidence if src == "jev" else None)


class DisciplineResolver:
    """学科判定 / 课程冻结分类 / 学科串解析（持有人 = `Pipe`）。"""

    # 宿主侧同名类属性（`Pipe.DISC_ALIASES` / `Pipe.DISC_SUBS`）在构造期镜像到本类 ——
    #   `split_disc` 是 `@classmethod`，`cls` 指本类；理由见文件头。
    _MIRRORED_CLASS_ATTRS = ("DISC_ALIASES", "DISC_SUBS")

    def __init__(self, owner: Any) -> None:
        self._p = owner
        self.last_verdict: Optional[DisciplineVerdict] = None
        self.retrieval_candidates: tuple[DisciplineVerdict, ...] = ()
        _owner_cls = type(owner)
        for _n in self._MIRRORED_CLASS_ATTRS:
            setattr(type(self), _n, getattr(_owner_cls, _n))

    def _prompts(self) -> PromptRegistry:
        return PromptRegistry(str(getattr(self._p.valves, "runtime_dir", "") or ""))

    def select_discipline(self, text: str) -> Tuple[str, str]:
        # 1) 课程注册表（若可达）2) 关键词 3) 默认
        low = text.lower()
        kw = {
            "medical": ["肺炎", "心梗", "病理", "临床", "诊断", "疾病", "解剖", "生理", "药理", "症状", "发热"],
            "cs": ["数据结构", "算法", "编译", "数据库", "操作系统", "指针", "内存", "进程", "线程", "tcp", "缓存", "红黑树", "哈希"],
            "math": ["证明", "定理", "积分", "极限", "级数", "复变", "留数", "线性代数", "矩阵", "群", "拓扑"],
            "engineering": ["电路", "信号", "傅里叶", "拉普拉斯", "滤波器", "运放", "电磁", "麦克斯韦", "dsp", "调制", "传输线", "采样", "放大器", "卷积"],
            "physics": ["物理", "力学", "热学", "光学", "电势", "保守场", "熵", "动量", "波动", "physics"],
            "chemistry": ["化学", "分子", "反应", "平衡", "酸碱", "有机", "无机", "chemistry"],
        }
        scores = {k: sum(1 for w in ws if w in low) for k, ws in kw.items()}
        best = max(scores, key=lambda k: scores[k])
        if scores[best] == 0:
            return "neutral", "无命中关键词"
        return best, f"关键词 {best}={scores[best]}"

    async def kev_discipline(self, text: str) -> Tuple[str, str]:
        """Kev choice 学科分类，失败回落关键词。

        Kev 分类过阈值（概率边际 ≥ `persona_margin`，或无概率时置信度 ≥ 0.5）时才采信。
        """
        low_confidence = False
        self.retrieval_candidates = ()
        if self._p.valves.enable_kev_discipline and (text or "").strip():
            registry = self._prompts()
            q = {"discipline": {"type": "choice",
                                "instructions": registry.get("discipline/kev_question"),
                                "criteria": {
                                    key: registry.get("discipline/kev_criteria_" + key)
                                    for key in ("math", "engineering", "cs", "medical",
                                                "physics", "chemistry", "neutral")
                                }}}
            try:
                # The deadline stops the client's retries; httpx counts its timeout per phase, so only
                # wait_for bounds the wait. The thread may still finish later, and its answer goes nowhere:
                # state is written below, by this coroutine alone.
                res = await asyncio.wait_for(
                    asyncio.to_thread(self._p._call_sysone, text[:1500], q, 0.0,
                                      deadline=time.monotonic() + JUDGE_SECONDS),
                    timeout=JUDGE_SECONDS)
                dj = ((res or {}).get("answers") or {}).get("discipline") or {}
                probabilities = dj.get("probabilities", {}) if isinstance(dj, dict) else {}
                candidates = []
                if isinstance(probabilities, dict):
                    for main, raw in probabilities.items():
                        if main not in DisciplineVerdict.VALID_MAIN or main == "other":
                            continue
                        try:
                            score = float(raw)
                        except (TypeError, ValueError):
                            continue
                        if not isinstance(raw, bool) and math.isfinite(score) and 0 < score <= 1:
                            candidates.append(DisciplineVerdict(main, "jev", confidence=score))
                picked, conf, accepted, had_probs = self._kev_pick(dj)
                self.retrieval_candidates = tuple(sorted(
                    candidates, key=lambda v: (-v.confidence, v.main)))
                if picked and picked != "neutral" and accepted:
                    self.last_verdict = DisciplineVerdict.normalize(picked, source="jev", confidence=conf)
                    return picked, f"Kev 分类（{picked} {conf:.2f}）"
                low_confidence = not accepted and bool(had_probs or (picked and picked != "neutral"))
            except asyncio.TimeoutError:
                self._p._log("warning", "kev_discipline_timeout", total_s=JUDGE_SECONDS)
            except Exception as e:
                self.retrieval_candidates = ()
                # log.info 不够：学科判断会悄悄降级成关键词回落
                self._p._log("warning", "kev_discipline_failed", err=str(e)[:120])
        d, s = self._p._select_discipline(text)
        self.last_verdict = (
            DisciplineVerdict(main="other", source="none")
            if low_confidence or not d or str(d).strip().lower() == "neutral"
            else DisciplineVerdict.normalize(d, source="keyword")
        )
        return d, "关键词回落（" + s + "）"

    def course_discipline(self, course: Optional[str]) -> Optional[str]:
        # 不按名字查 course_registry.json，学科只来自 DeepTutor 课程块（未绑定 → None）。
        source = getattr(self._p, "_course_src", None)
        return source.discipline_for(course) if source is not None else None

    @classmethod
    def split_disc(cls, raw: str) -> Tuple[str, str]:
        """`medical:clinical` → ("medical","clinical")；别名归一、小写。"""
        return DisciplineVerdict._split(raw, cls.DISC_ALIASES, cls.DISC_SUBS)

    def _kev_pick(self, answer: Any) -> Tuple[str, float, bool, bool]:
        ans = answer if isinstance(answer, dict) else {}
        probs = ans.get("probabilities") if isinstance(ans.get("probabilities"), dict) else {}
        if probs:
            picked, raw_p = max(probs.items(), key=lambda kv: float(kv[1]))
            conf = float(raw_p)
            margin = conf - max((float(v) for k, v in probs.items() if k != picked), default=0.0)
            return picked, conf, margin >= self._p.valves.persona_margin, True
        conf = float(ans.get("confidence", 0) or 0)
        return ans.get("choice") or "", conf, conf >= 0.5, False
