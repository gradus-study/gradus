# Modified by the Gradus project, 2026.
"""Convert stored note blocks to Markdown and remove sub-page fields.

Keep this one-time script until the production notes migration and rollback
window are complete, then delete it and its tests.

Dry-run the migration with ``--data-root`` first. ``--apply`` writes backups
beside every changed manifest before replacing it atomically.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

CONVERTIBLE_BLOCK_TYPES = frozenset(
    {
        "paragraph",
        "heading",
        "toggleHeading",
        "bulletListItem",
        "numberedListItem",
        "checkListItem",
        "toggleListItem",
        "quote",
        "callout",
        "codeBlock",
        "table",
        "image",
        "video",
        "audio",
        "file",
        "divider",
        "math",
        "learning",
        "noteUpload",
        "clip",
        "webCard",
        "htmlEmbed",
        "taskView",
        "tableOfContents",
        "noteColumn",
        "noteColumns",
    }
)


class MigrationError(RuntimeError):
    """A note cannot be migrated without guessing or losing content."""


def safe_link(value: str) -> bool:
    """Only links the editor can display without executing page-provided code."""
    return isinstance(value, str) and (
        not value or bool(re.match(r"^(https?://|mailto:|/(?!/)|#)", value, re.I))
    )


def inline_markdown(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    result = []
    for item in content:
        if not isinstance(item, dict):
            continue
        text = (
            str(item.get("text", ""))
            if item.get("type") == "text"
            else inline_markdown(item.get("content"))
        )
        if item.get("type") in {"math", "inlineMath"}:
            text = "$" + str(item.get("props", {}).get("formula", "")) + "$"
        if item.get("type") == "pageLink":
            props = item.get("props", {})
            text = f"[{props.get('title', 'Page')}](/co-writer/{props.get('pageId', '')})"
        if item.get("type") == "noteDate":
            text = str(item.get("props", {}).get("date", ""))
        styles = item.get("styles") or {}
        for key, marker in (("code", "`"), ("bold", "**"), ("italic", "*"), ("strike", "~~")):
            if styles.get(key):
                text = marker + text + marker
        if item.get("type") == "link":
            text = f"[{text}]({item.get('href', '')})"
        result.append(text)
    return "".join(result)


def blocks_to_markdown(blocks: list[dict[str, Any]], depth: int = 0) -> str:
    parts = []
    for block in blocks:
        kind, props = block.get("type"), block.get("props") or {}
        text = inline_markdown(block.get("content"))
        if kind in {"heading", "toggleHeading"}:
            text = "#" * max(1, min(6, int(props.get("level", 1)))) + " " + text
        elif kind in ("bulletListItem", "numberedListItem", "checkListItem", "toggleListItem"):
            prefix = {
                "bulletListItem": "- ",
                "numberedListItem": "1. ",
                "toggleListItem": "- ",
                "checkListItem": "- [x] " if props.get("checked") else "- [ ] ",
            }[kind]
            text = prefix + text
        elif kind in {"quote", "callout"}:
            text = "\n".join("> " + line for line in text.splitlines())
        elif kind == "codeBlock":
            fence = "`" * max(3, max((len(m[0]) + 1 for m in re.finditer(r"`+", text)), default=3))
            text = f"{fence}{props.get('language', '')}\n{text}\n{fence}"
        elif kind in ("image", "video", "audio", "file"):
            text = f"{'!' if kind == 'image' else ''}[{props.get('caption') or props.get('name', kind)}]({props.get('url', '')})"
        elif kind == "table":
            rows = (block.get("content") or {}).get("rows", [])
            lines = [
                "| "
                + " | ".join(
                    inline_markdown(c.get("content") if isinstance(c, dict) else c)
                    .replace("|", "\\|")
                    .replace("\n", "<br>")
                    for c in row.get("cells", [])
                )
                + " |"
                for row in rows
            ]
            if lines:
                lines.insert(1, "| " + " | ".join("---" for _ in rows[0].get("cells", [])) + " |")
            text = "\n".join(lines)
        elif kind == "webCard":
            text = f"[{props.get('title') or props.get('url', '')}]({props.get('url', '')})\n\n{props.get('description', '')}"
        elif kind == "htmlEmbed":
            source = str(props.get("source", ""))
            fence = "`" * max(
                3, max((len(m[0]) + 1 for m in re.finditer(r"`+", source)), default=3)
            )
            text = f"{fence}html\n{source}\n{fence}"
        elif kind == "taskView":
            text = "[Workspace tasks](/kanban)"
        elif kind == "tableOfContents":
            text = ""
        elif kind == "divider":
            text = "---"
        elif kind == "math":
            text = "$$\n" + str(props.get("formula", "")) + "\n$$"
        elif kind in ("learning", "clip"):
            text = str(props.get("markdown") or props.get("prompt") or props.get("title") or "")
            if kind == "learning":
                data = json.loads(props.get("data", "{}"))
                if props.get("kind") == "flashcards" and data.get("cards"):
                    text = "\n\n".join(
                        f"**{c.get('front', '')}**\n\n{c.get('back', '')}" for c in data["cards"]
                    )
                if props.get("kind") == "quiz" and data.get("questions"):
                    questions = []
                    for q in data["questions"]:
                        options = q.get("options") or {}
                        option_text = (
                            "\n".join(f"- {k}: {v}" for k, v in options.items())
                            if isinstance(options, dict)
                            else ""
                        )
                        questions.append(
                            f"{q.get('question', '')}\n\n{option_text}\n\nAnswer: {q.get('correct_answer', '')}\n\n{q.get('explanation', '')}"
                        )
                    text = "\n\n".join(questions)
                if props.get("kind") == "timeline" and data.get("events"):
                    text = "\n\n".join(
                        f"{e.get('date', '')} — {e.get('title', '')}\n{e.get('description', '')}"
                        for e in data["events"]
                    )
                for item in data.get("workspace_items", []) or data.get("artifacts", []):
                    if safe_link(item.get("url", "")) and item.get("url"):
                        text += f"\n\n[{item.get('filename') or item.get('title') or 'Media'}]({item['url']})"
            if props.get("sourceUrl") and safe_link(props["sourceUrl"]):
                text += f"\n\n[Source]({props['sourceUrl']})"
        if text:
            parts.append("\n".join("  " * depth + line for line in text.splitlines()))
        if block.get("children"):
            parts.append(
                blocks_to_markdown(
                    block["children"], depth if kind in {"noteColumns", "noteColumn"} else depth + 1
                )
            )
    return "\n\n".join(parts)


def _validate_types(blocks: Any, doc_id: str) -> None:
    if not isinstance(blocks, list):
        raise MigrationError(f"{doc_id}: blocks is not a list")
    for block in blocks:
        if not isinstance(block, dict):
            raise MigrationError(f"{doc_id}: block is not an object")
        kind = block.get("type")
        if kind not in CONVERTIBLE_BLOCK_TYPES:
            raise MigrationError(f"{doc_id}: unsupported block type {kind!r}")
        children = block.get("children", [])
        if children:
            _validate_types(children, doc_id)


def _manifest_paths(data_root: Path) -> list[Path]:
    # Notes live under every account's and every content workspace's
    # ``co-writer/documents``; search the whole data root so none is missed.
    manifests: list[Path] = []
    for dirpath, dirnames, _ in os.walk(data_root, followlinks=False):
        here = Path(dirpath)
        for name in dirnames:
            if (here / name).is_symlink() and here.name in {"co-writer", "documents"}:
                raise MigrationError(f"refusing symlink notes directory: {here / name}")
        if here.name == "documents" and here.parent.name == "co-writer":
            for name in sorted(dirnames):
                manifest = here / name / "manifest.json"
                if name.startswith("doc_") and (manifest.exists() or manifest.is_symlink()):
                    manifests.append(manifest)
    return sorted(manifests)


def _read_plan(manifest: Path) -> tuple[str, dict[str, Any], str | None]:
    if manifest.is_symlink() or manifest.parent.is_symlink():
        raise MigrationError(f"refusing symlink manifest path: {manifest}")
    doc_id = manifest.parent.name.removeprefix("doc_")
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MigrationError(f"{doc_id}: cannot read manifest: {exc}") from exc
    if not isinstance(payload, dict):
        raise MigrationError(f"{doc_id}: manifest is not an object")
    converted = None
    if payload.get("blocks") is not None:
        try:
            _validate_types(payload["blocks"], doc_id)
            converted = blocks_to_markdown(payload["blocks"])
        except MigrationError:
            raise
        except Exception as exc:
            raise MigrationError(f"{doc_id}: block conversion failed: {exc}") from exc
    return doc_id, payload, converted


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def migrate(data_root: Path, *, apply: bool) -> int:
    plans = []
    failures = []
    for manifest in _manifest_paths(data_root):
        try:
            doc_id, payload, converted = _read_plan(manifest)
            equal = converted is None or converted == payload.get("content", "")
            count = len(payload.get("blocks", [])) if isinstance(payload.get("blocks"), list) else 0
            print(f"{doc_id}: blocks={count}, content_matches={equal}")
            if converted is not None and not equal:
                failures.append(f"{doc_id}: converted Markdown differs from stored content")
            plans.append((manifest, doc_id, payload, converted))
        except MigrationError as exc:
            failures.append(str(exc))
    if failures:
        raise MigrationError("migration preflight failed:\n" + "\n".join(failures))
    changes = [
        (manifest, doc_id, payload, converted)
        for manifest, doc_id, payload, converted in plans
        if "blocks" in payload or "parent_id" in payload
    ]
    if not apply:
        print(f"dry run: {len(changes)} manifest(s) would change")
        return len(changes)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backups = []
    for manifest, doc_id, payload, converted in changes:
        backup = manifest.with_name(f"{manifest.name}.blocks-to-markdown-{stamp}.bak")
        if backup.exists() or backup.is_symlink():
            raise MigrationError(f"{doc_id}: backup already exists: {backup}")
        backups.append((manifest, doc_id, payload, converted, backup))
    for manifest, doc_id, payload, converted, backup in backups:
        backup.write_bytes(manifest.read_bytes())
    for manifest, doc_id, payload, converted, backup in backups:
        payload = dict(payload)
        if converted is not None:
            payload["content"] = converted
        payload.pop("blocks", None)
        payload.pop("parent_id", None)
        _atomic_write(manifest, payload)
        print(f"{doc_id}: migrated; backup={backup.name}")
    return len(changes)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True, help="Runtime data directory")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run", action="store_true", help="Show changes without writing (default)"
    )
    mode.add_argument("--apply", action="store_true", help="Back up and migrate manifests")
    args = parser.parse_args()
    try:
        migrate(args.data_root, apply=args.apply)
    except MigrationError as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
