"""Helpers for the merged prompt layout (test support only)."""

from __future__ import annotations

import pathlib
import re
from typing import List, Set, Tuple

from tm.infra.prompt_registry import PromptRegistry


class PromptLayout:
    """Read logical prompt names and mark every section of a copied prompt tree."""

    MARKER = re.compile(r"^<!-- prompt: (.+?) -->\r?\n?$")

    @classmethod
    def read(cls, prompts_dir: pathlib.Path | str, name: str) -> str:
        """Text of logical prompt ``name``; a trailing ``.md`` is accepted for old callers."""
        raw = str(name)
        if raw.endswith(".md"):
            raw = raw[:-3]
        return PromptRegistry(pathlib.Path(prompts_dir).parent).get(raw)

    @classmethod
    def names(cls, prompts_dir: pathlib.Path | str, prefix: str = "") -> List[str]:
        """Sorted logical names, optionally restricted to ``prefix`` (e.g. ``style/``)."""
        return sorted(name for name in cls.logical_names(prompts_dir) if name.startswith(prefix))

    @classmethod
    def sections(cls, path: pathlib.Path) -> List[str]:
        return [
            match.group(1)
            for line in path.read_text(encoding="utf-8").splitlines(keepends=True)
            if (match := cls.MARKER.match(line))
        ]

    @classmethod
    def logical_names(cls, prompts_dir: pathlib.Path | str) -> Set[str]:
        root = pathlib.Path(prompts_dir)
        names: Set[str] = set()
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            if path.is_symlink():
                continue
            if path.name == "README.md":
                continue
            relative = path.relative_to(root).as_posix()
            if path.suffix == ".json":
                if path.name == "_versions.json":
                    # Version metadata for the JSON assets, not a prompt asset itself.
                    continue
                names.add(relative)
                continue
            if path.parent == root and path.suffix == ".md":
                sections = cls.sections(path)
                if not sections:
                    names.add(path.stem)
                for section in sections:
                    names.add(f"{path.stem}/{section}")
                continue
            names.add(relative[:-3] if relative.endswith(".md") else relative)
        return names

    @classmethod
    def mark_tree(cls, prompts_dir: pathlib.Path | str, marker: str) -> None:
        root = pathlib.Path(prompts_dir)
        for path in root.rglob("*.md"):
            if path.is_symlink():
                continue
            text = path.read_text(encoding="utf-8")
            lines = text.splitlines(keepends=True)
            spans: List[Tuple[int, int]] = []
            offset = 0
            for line in lines:
                match = cls.MARKER.match(line)
                if match:
                    spans.append((offset, offset + len(line)))
                offset += len(line)
            if not spans:
                path.write_text(text + marker, encoding="utf-8")
                continue
            inserts: List[int] = []
            for index, (_start, body_start) in enumerate(spans):
                end = spans[index + 1][0] if index + 1 < len(spans) else len(text)
                if index + 1 < len(spans) and text[:end].endswith("\n\n"):
                    inserts.append(end - 2)
                elif index + 1 == len(spans) and text.endswith("\n"):
                    inserts.append(len(text) - 1)
                else:
                    inserts.append(end)
            for position in sorted(inserts, reverse=True):
                text = text[:position] + marker + text[position:]
            path.write_text(text, encoding="utf-8")
