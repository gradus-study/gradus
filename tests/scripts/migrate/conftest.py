# MIT-licensed project file (not derived from DeepTutor sources).
"""Shared synthetic fixtures for the library migration tests (synthetic data only)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tests._support.pdf_fixtures import PDFBuilder


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch, request):
    from deeptutor.multi_user import paths

    if not request.node.get_closest_marker("no_account"):
        request.getfixturevalue("explicit_account")
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", tmp_path / "home" / "data")
    monkeypatch.setattr(paths, "_path_services", {})


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def pdf_bytes(tag: str) -> bytes:
    doc = PDFBuilder()
    doc.add_page(width=595, height=842).text((60, 722), f"SYNTH {tag} plain text", fontsize=11)
    return doc.to_bytes()


def row(
    kb: str, filename: str, file_id: str, ext: str, status: str = "LOCAL_PDF"
) -> dict[str, Any]:
    return {
        "kb": kb,
        "filename": filename,
        "file_id": file_id,
        "ext": ext,
        "status": status,
        "pages": None,
    }


def inventory(tmp: Path, rows: list[dict[str, Any]]) -> Path:
    payload = {"pass": 2, "rows": rows, "tlf_A": {}, "tlf_B": {}, "textlayer_samples": []}
    return write(tmp / "inventory.json", json.dumps(payload, ensure_ascii=False))


def staging(tmp: Path, files: dict[str, dict[str, Any]] | None = None) -> Path:
    payload = {
        "schema": "staging_map",
        "version": 1,
        "files": files or {},
        "missing": [],
        "summary": {},
    }
    return write(tmp / "staging_map.json", json.dumps(payload, ensure_ascii=False))


def mapping(tmp: Path, **changes: Any) -> Path:
    kbs = {
        "kb_textbooks": {
            "display_name": "教材库",
            "purpose": "textbook",
            "tag_weights": {"笔记": 0.7},
        },
        "kb_manuals": {"display_name": "手册库", "purpose": "manual", "tag_weights": {}},
        "kb_curriculum": {"display_name": "培养方案库", "purpose": "curriculum", "tag_weights": {}},
        "kb_papers_a": {
            "display_name": "文献库",
            "purpose": "literature",
            "tag_weights": {},
        },
    }
    payload: dict[str, Any] = {
        "schema": "kb_mapping",
        "version": 1,
        "kbs": kbs,
        "owui_kb_targets": {
            "KB-1": "kb_textbooks",
            "KB-2": "kb_manuals",
            "KB-201": "kb_textbooks",
            "KB-204": "kb_papers_a",
        },
        "default_tags": {"KB-2": ["手册"], "KB-201": ["笔记"]},
        "discipline_by_owui_kb": {"KB-1": "electronics", "KB-2": "hardware", "KB-201": "medicine"},
        "source_kind_by_owui_kb": {"KB-201": "note"},
        "overrides": [],
        "exclude": [],
    }
    payload.update(changes)
    return write(tmp / "kb_mapping.json", json.dumps(payload, ensure_ascii=False))


def owui(src: Path, file_id: str, filename: str, body: str | bytes) -> str:
    data = body.encode("utf-8") if isinstance(body, str) else body
    write(src / "owui_uploads" / f"{file_id}_{filename}", data)
    return sha(data)


def paper_pdf(
    lead: str,
    pages: int = 3,
    *,
    cjk: bool = False,
    title: str | None = None,
    header: str | None = None,
    nonce: str = "",
) -> bytes:
    """Synthetic paper: optional journal header, optional big-font title, then body lines.

    ``cjk`` adds well over 200 CJK chars to page 1 (a compare version). ``nonce`` makes the
    bytes unique without changing the lead text.
    """
    doc = PDFBuilder()
    for index in range(pages):
        page = doc.add_page(width=595, height=842)
        if index == 0:
            y = 60
            if header:
                page.text((50, y), header, fontsize=8)
                y += 20
            if title:
                page.text((50, y + 20), title, fontsize=22)
                y += 60
            page.text((50, y), lead, fontsize=10)
            y += 20
            if cjk:
                for line in range(12):
                    text = "中文对照翻译测试内容" * 3
                    offset = line % len(text)
                    # Distinct runs prevent PDFium from merging adjacent lines as overprint.
                    page.text(
                        (50, y),
                        text[offset:] + text[:offset] + str(line),
                        fontname="STSong-Light",
                        fontsize=9,
                    )
                    y += 14
        page.text((50, 800), f"SYNTH page {index} {nonce}", fontsize=8)
    return doc.to_bytes()
