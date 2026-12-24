"""Enforce one context per PR against the merge-base with its target branch.

Contracts are exempt; unclaimed paths warn. The 跨上下文 label overrides only
the context count, not the provider-contract review gate.
"""

from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import subprocess

import yaml

if __package__:
    from ._common import CONTRACTS, changed_files, default_base_ref, labels_from_event, merge_base
else:
    from _common import CONTRACTS, changed_files, default_base_ref, labels_from_event, merge_base

ROOT = Path(__file__).resolve().parents[2]


def load_contexts(path: Path) -> dict[str, dict[str, list[str]]]:
    """Load and validate the path map without inferring unclaimed ownership."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("contexts"), dict):
        raise ValueError(f"{path}：缺少 contexts 映射；请按上下文包 §2 填写 paths 与 exclude。")
    contexts = raw["contexts"]
    for name, rule in contexts.items():
        if not isinstance(rule, dict) or not isinstance(rule.get("paths"), list):
            raise ValueError(f"{path}：{name} 缺少 paths 列表；请按上下文包 §2 补全。")
        for key in ("paths", "exclude"):
            if not isinstance(rule.get(key, []), list) or not all(
                isinstance(pattern, str) for pattern in rule.get(key, [])
            ):
                raise ValueError(f"{path}：{name}.{key} 必须是路径 glob 列表；请修正配置。")
    return contexts


def context_for_path(path: str, contexts: dict[str, dict[str, list[str]]]) -> str | None:
    """Resolve a path to at most one owner, respecting explicit exclusions."""
    owners = [
        name
        for name, rule in contexts.items()
        if any(fnmatchcase(path, glob) for glob in rule["paths"])
        and not any(fnmatchcase(path, glob) for glob in rule.get("exclude", []))
    ]
    if len(owners) > 1:
        raise ValueError(
            f"{path}：contexts.yml 重复归属（{'、'.join(owners)}）；"
            "请按上下文包 §2 增加 exclude，保留唯一所有者。"
        )
    return owners[0] if owners else None


def check_scope(
    paths: list[str], labels: set[str], contexts: dict[str, dict[str, list[str]]]
) -> tuple[list[str], list[str]]:
    """Return warnings and actionable failures for a synthetic or real PR."""
    warnings, failures = [], []
    grouped: dict[str, list[str]] = {}
    for path in sorted(paths):
        if path.startswith(CONTRACTS):
            continue
        owner = context_for_path(path, contexts)
        if owner:
            grouped.setdefault(owner, []).append(path)
        else:
            warnings.append(
                f"警告：{path} 未映射上下文，不阻止合并；若上下文包已认领，"
                "请据其 §2 更新 contexts.yml，否则保持未映射。"
            )
    if len(grouped) > 1 and "跨上下文" not in labels:
        details = "；".join(f"{owner}：{', '.join(files)}" for owner, files in grouped.items())
        failures.append(
            f"失败：本 PR 涉及多个上下文（{details}）。一次只改一块，请拆成每上下文一个 PR；"
            "要动两块之间的接口，先把接口商量好，见 docs/rules/working-together.md。确需跨上下文时添加「跨上下文」标签。"
        )
    return warnings, failures


def main() -> int:
    """Check the current checkout using labels from GITHUB_EVENT_PATH."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--base-ref", default=default_base_ref())
    parser.add_argument("--event", default=os.environ.get("GITHUB_EVENT_PATH"))
    args = parser.parse_args()
    try:
        base = merge_base(args.repo, args.base_ref)
        warnings, failures = check_scope(
            list(changed_files(args.repo, base)),
            labels_from_event(args.event),
            load_contexts(args.repo / "contexts.yml"),
        )
        for message in [*warnings, *failures]:
            print(message)
        if not failures:
            print(f"上下文范围检查通过（merge-base {base[:12]}）。")
        return bool(failures)
    except (
        ValueError,
        OSError,
        subprocess.CalledProcessError,
        yaml.YAMLError,
        json.JSONDecodeError,
    ) as exc:
        print(f"失败：上下文检查无法完成：{exc}；请修复 contexts.yml、事件文件或 Git 历史后重跑。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
