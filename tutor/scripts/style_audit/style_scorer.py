# -*- coding: utf-8 -*-
"""Offline AI-slop audit: L1 lexicon and L2 statistics using local regexes.

语义：0-100，越低越好。<=15 过；15-30 灰区；>30 失败，仅供离线审计。
来源：stop-slop-zh（词表+密度阈值+量规）× Humanizer-zh（语境豁免原则：
     模式清单是检查线索不是黑名单；术语/有功能用法不计分）。
"""
import json
import os
import re

_RULES_CACHE = {"mtime": -1.0, "data": None}
_EXEMPT_CACHE = {"mtime": -1.0, "data": None}
# 判据文件加载失败**必须留痕**：空规则集会**静默通过全部检查**
#   （L1/L2 恒 0 分、gray=False、永不进 L3）—— 与"评分层没在跑"等价。
# The offline caller must inspect rules_loaded and load_error before interpreting scores.
LAST_LOAD_ERROR = {"rules": "", "exempt": ""}


def _load_rules(style_dir: str):
    p = os.path.join(style_dir, "taste_lexicon.json")
    try:
        mt = os.path.getmtime(p)
        if _RULES_CACHE["mtime"] != mt:
            _RULES_CACHE["data"] = json.load(open(p, encoding="utf-8"))
            _RULES_CACHE["mtime"] = mt
        LAST_LOAD_ERROR["rules"] = ""
    except Exception as _e:
        LAST_LOAD_ERROR["rules"] = f"{type(_e).__name__}: {_e}｜{p}"
        _RULES_CACHE["data"] = {"S": {"patterns": {}}, "A": {"patterns": {}},
                                "B": {"patterns": {}}, "L2_stats": {"rules": []},
                                "gray_zone": {"low": 15, "high": 30}}
    return _RULES_CACHE["data"]


def _load_exempt(style_dir: str):
    p = os.path.join(style_dir, "exempt_terms.json")
    try:
        mt = os.path.getmtime(p)
        if _EXEMPT_CACHE["mtime"] != mt:
            d = json.load(open(p, encoding="utf-8"))
            _EXEMPT_CACHE["data"] = d
            _EXEMPT_CACHE["mtime"] = mt
        LAST_LOAD_ERROR["exempt"] = ""
    except Exception as _e:
        LAST_LOAD_ERROR["exempt"] = f"{type(_e).__name__}: {_e}｜{p}"
        _EXEMPT_CACHE["data"] = {"default": []}
    return _EXEMPT_CACHE["data"]


_STRUCT_LINE = re.compile(r"^\s*(?:\||#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s)")
_TABLE_SEP = re.compile(r"^\s*\|?[\s:\-|]+\|?\s*$")


def _prose_only(text: str) -> str:
    """去掉 markdown 结构行（表格/标题/列表/引用/表格分隔行）后剩下的**散文**。

    为什么：L2 的 `sentence_monotone` / `para_monotone` 是**文风**指标（判断"人味"），
    但列表项/表格行天然"短且整齐" → 会被误判成"句长节奏单调"，进而**惩罚一切分点与表格**。
    结构是**排版**不是文风，故 L2 统计只在散文上跑。
    """
    out = []
    for line in (text or "").splitlines():
        if _STRUCT_LINE.match(line) or _TABLE_SEP.match(line):
            continue
        out.append(line)
    return "\n".join(out)


def _next_is_block(text: str, pos: int) -> bool:
    """命中点所在行之后是否紧跟块级结构（列表/表格/标题）——用于豁免"列表引导语"。"""
    tail = text[pos:]
    nl = tail.find("\n")
    if nl < 0:
        return False
    for line in tail[nl + 1:].splitlines():
        if not line.strip():
            continue
        return bool(_STRUCT_LINE.match(line)) or bool(_TABLE_SEP.match(line))
    return False


def _sent_lengths(text: str):
    sents = [s.strip() for s in re.split(r"[。！？!?]+", text) if s.strip()]
    return [len(s) for s in sents]


def ai_taste_l12(text: str, discipline: str, style_dir: str) -> dict:
    """L1 词表层 + L2 统计层。返回 {score, flags:[{span,text,reason,score}], gray_zone}。"""
    rules = _load_rules(style_dir)
    ex = _load_exempt(style_dir)
    exempt = set(ex.get(discipline) or []) | set(ex.get("default") or [])
    n = max(len(text), 1)
    per1k = n / 1000.0
    prose = _prose_only(text)          # L2 文风统计只在散文上跑
    flags = []
    flags = []
    score = 0
    score = 0

    _LEADIN_KEYS = {"meta_comment", "eightleg_connect"}   # 列表/分节的合法引导语

    def flag(cat, pat_key, span, pts, reason, pos=None):
        nonlocal score
        # 语境豁免（Humanizer：单词条命中不算，回到上下文）——
        # 命中片段若包含学科术语/功能词，整条跳过
        if any(e in span for e in exempt):
            return
        # 结构引导语豁免：命中后紧接列表/表格/标题 → 是排版引导，不是套话
        if pat_key in _LEADIN_KEYS and pos is not None and _next_is_block(text, pos):
            return
        score += pts
        flags.append({"span_id": f"{cat}:{pat_key}:{len(flags)}",
                      "text": span, "reason": reason, "score": pts,
                      "constraint": "改写为直接陈述；不丢失否定/条件/范围；不新增事实"})

    # ── L1 · S 档（强指纹 6 分）──
    for key, pats in rules.get("S", {}).get("patterns", {}).items():
        for pat in pats:
            for m in re.finditer(pat, text):
                flag("S", key, m.group(0), 6, f"强指纹[{key}]")

    # ── L1 · A 档（结构套话 3 分）──
    for key, pats in rules.get("A", {}).get("patterns", {}).items():
        for pat in pats:
            for m in re.finditer(pat, text):
                flag("A", key, m.group(0), 3, f"结构套话[{key}]", m.start())

    # ── L1 · B 档（密度阈值，超阈每处 1 分）──
    for key, spec in rules.get("B", {}).get("patterns", {}).items():
        hits = []
        for pat in spec["list"]:
            hits.extend(m.group(0) for m in re.finditer(pat, text))
        hits = [h for h in hits if not any(e in h for e in exempt)]
        limit = spec["per1k"] * max(per1k, 1.0)
        excess = len(hits) - int(limit)
        if excess > 0:
            # 只报超出部分（按出现序最后 excess 个）
            for h in hits[-excess:]:
                flag("B", key, h, 1, f"密度超阈[{key}] {len(hits)}处/限{limit:.1f}")

    # ── L2 · 统计句式 ──
    for rule in rules.get("L2_stats", {}).get("rules", []):
        rid = rule["id"]
        if rid == "parallel_triple":
            for m in re.finditer(rule["pat"], text):
                flag("L2", rid, m.group(0), rule["score_each"], rule["reason"])
        elif rid == "like_this":
            hits = list(re.finditer(rule["pat"], text))
            if len(hits) > rule["per1k"] * max(per1k, 1.0):
                for m in hits[1:]:  # 首个豁免（解释性比喻额度）
                    flag("L2", rid, m.group(0), rule["score_each"], rule["reason"])
        elif rid == "dash_overuse":
            for para in text.split("\n"):
                cnt = para.count("——")
                if cnt > rule["max_per_para"]:
                    flag("L2", rid, para.strip()[:30], rule["score_each"] * (cnt - rule["max_per_para"]),
                         rule["reason"])
        elif rid == "sentence_monotone":
            lens = _sent_lengths(prose)
            run = 1
            for i in range(1, len(lens)):
                if abs(lens[i] - lens[i - 1]) <= rule["band"]:
                    run += 1
                    if run >= rule["consec"]:
                        flag("L2", rid, f"连续{run}句", rule["score_each"], rule["reason"])
                        run = 1
                else:
                    run = 1
        elif rid == "para_monotone":
            paras = [p for p in prose.split("\n\n") if p.strip()]
            in_band = [p for p in paras
                       if rule["range"][0] <= len(p.strip()) <= rule["range"][1]]
            if paras and len(in_band) / len(paras) >= rule["ratio"] and len(paras) >= 4:
                flag("L2", rid, f"{len(in_band)}/{len(paras)}段", rule["score_each"], rule["reason"])

    gz = rules.get("gray_zone", {"low": 15, "high": 30})
    # 带上"判据到底加载到没有"：调用方据此把"空规则集"报成 skipped（可见），
    #   而不是让"恒 0 分"伪装成"文本很干净"。
    _lerr = LAST_LOAD_ERROR["rules"] or LAST_LOAD_ERROR["exempt"]
    return {"score": min(score, 100), "flags": flags,
            "gray": gz["low"] < score <= gz["high"],
            "fail": score > gz["high"],
            "rules_loaded": not _lerr, "load_error": _lerr}
