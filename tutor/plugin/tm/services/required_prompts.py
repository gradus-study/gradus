"""必需提示词清单：缺失或为空时拒绝静默降级。

规划器与写作器的契约文本不是可选素材：文件缺失时继续调用模型，等于让模型在没有契约的
情况下自由发挥，而且日志里看不出问题。所以启动时按清单逐项检查。
"""

from __future__ import annotations

import os
import re
from typing import List, Tuple

from ..infra.prompt_registry import PromptRegistry


class RequiredPromptsMissing(RuntimeError):
    """启动检查发现提示词资产或资产清单缺失、为空。"""

    def __init__(self, missing: List[str]) -> None:
        self.missing = tuple(str(p) for p in missing)
        super().__init__(
            "required prompt files are missing or empty:\n"
            + "\n".join(f"  - {path}" for path in self.missing)
        )


class RequiredPrompts:
    """启动期提示词清单：INVENTORY 记录的全部资产。"""

    PROMPTS_DIR = "prompts"
    #: 仓库内的资产清单；容器镜像由 Dockerfile 一并复制。
    INVENTORY_PATH = os.path.abspath(os.path.join(
        os.path.dirname(__file__), os.pardir, os.pardir, os.pardir,
        "docs", "prompts", "INVENTORY.md"))
    _INVENTORY_ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|")

    def __init__(self, runtime_dir: str | os.PathLike[str]) -> None:
        self.runtime_dir = os.path.abspath(os.fspath(runtime_dir)) if runtime_dir is not None else ""

    @property
    def prompts_dir(self) -> str:
        return os.path.join(self.runtime_dir, self.PROMPTS_DIR)

    def inventory_names(self) -> List[str]:
        """``docs/prompts/INVENTORY.md`` 第一列的全部资产名。

        清单本身缺失或为空时直接让启动检查失败；静默放行会把
        “校验全部提示词资产”悄悄降级成“什么都不校验”。
        """
        try:
            with open(self.INVENTORY_PATH, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
        except OSError as exc:
            raise RequiredPromptsMissing([self.INVENTORY_PATH]) from exc
        names: List[str] = []
        for line in lines:
            match = self._INVENTORY_ROW.match(line)
            if match:
                names.append(match.group(1))
        if not names:
            raise RequiredPromptsMissing([self.INVENTORY_PATH])
        return names

    def expected(self) -> List[Tuple[str, str]]:
        """``(资产名, 完整路径)``，按清单顺序去重。"""
        registry = PromptRegistry(self.runtime_dir)
        return [(name, registry.path(name)) for name in dict.fromkeys(self.inventory_names())]

    def missing(self) -> List[str]:
        """返回缺失、不可读或内容为空的资产完整路径（启动检查用）。"""
        registry = PromptRegistry(self.runtime_dir)
        missing: List[str] = []
        for name, path in self.expected():
            try:
                text = registry.get(name)
            except OSError:
                missing.append(registry.where(name))
                continue
            if not text.strip():
                missing.append(registry.where(name))
        return missing

    def check(self) -> None:
        """启动检查：清单本身或任一提示词资产缺失、为空就抛 ``RequiredPromptsMissing``。"""
        missing = self.missing()
        if missing:
            raise RequiredPromptsMissing(missing)
