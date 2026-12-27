"""模型注册表：`model_registry.json` 的**唯一**读取/解析入口。

从 `teaching_pipe.Pipe` 抽出（原 `_load_registry` / `_key_for` / `_resolve_model` /
`_provider_of` / `_pick_by_tier` / `_gen` / `_gen_for_model` / `_apply_gen_*` 八个方法）。

覆盖三件事：
1. **来源优先级**：`Valves.registry_json`（热改，免同步容器文件）> `model_registry_path` 文件。
   valves 非空但 JSON 坏 → **绝不静默回落文件**（回落后配置漂移被完全掩盖），
   改为返回带 `version="__VALVES_JSON_BROKEN__"` 的哨兵，由 router 的版本闸门硬失败并输出诊断。
2. **模型 → (base_url, key, model_name, protocol)**：模型级 `protocol` > 供应商默认；未注册**不静默回退**
   （静默回退会把“规划器坏了”伪装成“正常”）。
3. **system prompt placement** (`instructions_as`, per model, default `"instructions"`): `"developer"`
   is for relays that drop Responses `instructions` / chat `system` but obey a developer-role item.
4. **tool support** (`tools`, per model, default true): `false` marks a model whose relay cannot
   take function tools, so tool-mode callers fall back to JSON output.
5. **generation 解析**：支持 `extends` 继承（深度限 5），产出显式的思考/effort/采样契约，
   再由 `apply_gen_responses` / `apply_gen_chatc` 写进请求体。

> 只读“注册表”这一层；**roles/tiers 的最终裁决**（`writer_id`/`planner_id`/`utility_id`，含
> `[TM]` 档位覆盖与 valves 兜底）仍留在 `Pipe`，因为它同时依赖 valves 与每轮会话态。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

log = logging.getLogger("teaching_manifold")

_EMPTY: Dict[str, Any] = {"providers": {}, "models": [], "tiers": {}, "systemone": {}}
_BROKEN_VERSION = "__VALVES_JSON_BROKEN__"
# Where the gateway puts the system prompt. "instructions" is the wire shape every existing
# model uses; "developer" sends it as a leading developer-role item instead, for relays that drop instructions.
INSTRUCTIONS_AS = ("instructions", "developer")


def default_jev_model() -> str:
    """Read the bundled registry so fallback models cannot drift from its default."""
    path = Path(__file__).resolve().parents[2] / "runtime" / "model_registry.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    return raw["systemone"]["providers"]["jev"]["model"]


def _default_read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def load_model_capabilities(capabilities_path: str) -> Dict[str, Any]:
    """Load and validate the deployment's model capability table."""
    path = Path(capabilities_path or Path(__file__).resolve().parents[2] / "runtime" / "model_capabilities.json")
    try:
        capabilities = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(
            f"model capabilities file {path} could not be read as JSON: {exc}"
        ) from exc
    if not isinstance(capabilities, dict):
        raise RuntimeError(
            f"model capabilities file {path} must be a JSON object, got "
            f"{type(capabilities).__name__}"
        )
    return capabilities


def model_has_vision(capabilities_path: str, model: str) -> bool:
    """Whether the capabilities file says the model accepts pictures; unlisted means no.

    ``model`` is the name sent to the gateway (a registry entry's ``model``), so a deployment whose
    gateway uses other names lists those in its own file. An empty path reads the bundled file.
    """
    capabilities = load_model_capabilities(capabilities_path)
    entry = capabilities.get(model)
    return isinstance(entry, dict) and bool(entry.get("vision"))


class ModelRegistry:
    """模型/端点/生成契约注册表的解析结果。"""

    def __init__(self, raw: Optional[Dict[str, Any]] = None, valves: Any = None) -> None:
        self.raw: Dict[str, Any] = raw if isinstance(raw, dict) else dict(_EMPTY)
        self.valves = valves

    # ── 加载 ────────────────────────────────────────────────────────────
    @classmethod
    def load(cls, valves: Any, read_text: Optional[Callable[[str], str]] = None) -> "ModelRegistry":
        """按 `registry_json`（valve）> `model_registry_path`（文件）解析。"""
        _read = read_text or _default_read_text
        raw = str(getattr(valves, "registry_json", "") or "").strip()
        if raw:
            try:
                return cls(json.loads(raw), valves)
            except Exception as e:  # noqa: BLE001
                # valves 非空但损坏：绝不静默回落文件（回落后配置漂移被完全掩盖，
                # 坏 JSON 静默回落会让 effort 改动长期不生效）。
                log.error("valves.registry_json 解析失败（%s），标记损坏以触发版本闸门", e)
                broken = dict(_EMPTY)
                broken["version"] = _BROKEN_VERSION
                return cls(broken, valves)
        raw = _read(str(getattr(valves, "model_registry_path", "") or ""))
        if not raw:
            return cls(dict(_EMPTY), valves)
        try:
            return cls(json.loads(raw), valves)
        except Exception as e:  # noqa: BLE001
            log.warning("model_registry 解析失败：%s", e)
            return cls(dict(_EMPTY), valves)

    # ── 便捷只读属性 ────────────────────────────────────────────────────
    @property
    def version(self) -> str:
        return str(self.raw.get("version") or "")

    @property
    def providers(self) -> Dict[str, Any]:
        return self.raw.get("providers") or {}

    @property
    def models(self) -> List[Dict[str, Any]]:
        return self.raw.get("models") or []

    # ── 供应商 / key ───────────────────────────────────────────────────
    def key_for(self, provider: str) -> str:
        p = self.providers.get(provider) or {}
        env = p.get("api_key_env") or ""
        v = self.valves
        if provider == "gomodel":
            return (getattr(v, "gomodel_api_key", "") or os.environ.get(env, "")
                    or p.get("api_key_fallback", ""))
        return os.environ.get(env, "") or p.get("api_key_fallback", "")

    def resolve_model(self, mid: str) -> Optional[Dict[str, Any]]:
        """按注册表 `id` 或底层 `model` 名匹配。"""
        for m in self.models:
            if m.get("id") == mid or m.get("model") == mid:
                return m
        return None

    def provider_of(self, mid: str) -> Tuple[str, str, str, str]:
        """→ `(base_url, api_key, model_name, protocol)`。未注册**不静默回退**，返回四空 → 上层报错。"""
        m = self.resolve_model(mid)
        if not m:
            return "", "", "", ""
        prov = self.providers.get(m.get("provider", "")) or {}
        proto = (m.get("protocol") or prov.get("protocol") or "responses").lower()
        return (prov.get("base_url", ""), self.key_for(m.get("provider", "")),
                m.get("model", ""), proto)

    def is_registered(self, mid: str) -> bool:
        """Whether a call can be addressed to ``mid``: the entry names a model and a known provider."""
        base_url, _key, model, _protocol = self.provider_of(mid)
        return bool(base_url and model)

    def instructions_as(self, mid: str) -> str:
        """Return the model's `instructions_as` option; unregistered or unset models get "instructions".

        An unknown value raises ValueError: silently falling back would send the prompt to a
        channel the relay is known to drop, so the call must fail visibly instead.
        """
        value = (self.resolve_model(mid) or {}).get("instructions_as")
        if value is None:
            return INSTRUCTIONS_AS[0]
        if value not in INSTRUCTIONS_AS:
            raise ValueError(f"model_registry: {mid!r} instructions_as={value!r} not in {INSTRUCTIONS_AS}")
        return value

    def supports_tools(self, mid: str) -> bool:
        """Whether calls to the model may carry function tools.

        A model entry sets ``"tools": false`` when its relay rejects or ignores tool
        definitions; callers then ask for plain JSON output instead. Unset, unregistered and
        any other value mean the model takes tools, which is what every current entry does.
        """
        return (self.resolve_model(mid) or {}).get("tools") is not False

    # ── tiers（按学科 + 档位挑模型 id）──────────────────────────────────
    def pick_by_tier(self, role: str, tier: str, discipline: str = "") -> str:
        """两层结构：`tiers[role][discipline|default]` → `{simple|complex}` 或 `{standard|high|fast}`
        → model_id。字符串节点直接返回；字典节点按 tier 取，回退 standard/simple/complex。"""
        tiers = (self.raw.get("tiers") or {}).get(role) or {}
        node = tiers.get(discipline) if (discipline and discipline in tiers) else tiers.get("default")
        if node is None:
            node = tiers.get("default") or tiers.get("standard") or ""
        if isinstance(node, str):
            return node
        if isinstance(node, dict):
            for key in (tier, "standard", "simple", "complex"):
                if node.get(key):
                    return node[key]
        return ""

    # ── generation（思考/effort/采样）──────────────────────────────────
    def gen(self, ref: Any) -> Dict[str, Any]:
        """解析 generation：支持 `extends` 继承（深度限 5），`_comment`/`note` 不进结果。"""
        gens = self.raw.get("generation") or {}

        def resolve(x: Any, depth: int = 0) -> Dict[str, Any]:
            if depth > 5:
                return {}
            g = gens.get(x) if isinstance(x, str) else (x if isinstance(x, dict) else {})
            g = g or {}
            merged = dict(resolve(g.get("extends"), depth + 1)) if g.get("extends") else {}
            for k, v in g.items():
                if k in ("extends", "_comment", "note"):
                    continue
                merged[k] = v
            return merged

        return resolve(ref)

    def gen_for_model(self, mid: str) -> Dict[str, Any]:
        return self.gen((self.resolve_model(mid) or {}).get("generation"))

    # ── 写进请求体 ─────────────────────────────────────────────────────
    @staticmethod
    def apply_gen_responses(body: Dict[str, Any], gen: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Responses 协议思考契约：`effort` → `reasoning:{effort}`。
        不要用 `effort=none`：有的网关不认识，会按默认强度思考；要少思考用 `minimal` 或 `low`。"""
        if not gen:
            return body
        if gen.get("effort"):
            body["reasoning"] = {"effort": gen["effort"]}
        return body

    @staticmethod
    def apply_gen_chatc(body: Dict[str, Any], gen: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """Chat Completions 分支思考契约（第二协议，模型级 `protocol` 才走）。"""
        if not gen:
            return body
        th = gen.get("thinking") or {}
        if th.get("on") is False:
            body.update(th.get("thinking_off_payload") or {"enable_thinking": False})
        if gen.get("effort"):
            body["reasoning_effort"] = gen["effort"]
        return body
