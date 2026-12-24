"""MIME resolution for served files must not rely on /etc/mime.types."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from deeptutor.utils.file_types import FileTypeRouter


def test_mime_type_for_resolves_explicit_types_without_system_mime_db(monkeypatch) -> None:
    monkeypatch.setattr(mimetypes, "guess_type", lambda _url, strict=True: (None, None))

    assert (
        FileTypeRouter.mime_type_for("slides.pptx")
        == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )
    assert (
        FileTypeRouter.mime_type_for(Path("DECK.PPTX"))
        == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )
    assert (
        FileTypeRouter.mime_type_for("report.docx")
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert (
        FileTypeRouter.mime_type_for("sheet.xlsx")
        == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert FileTypeRouter.mime_type_for("paper.pdf") == "application/pdf"
    assert FileTypeRouter.mime_type_for("book.epub") == "application/epub+zip"
    assert FileTypeRouter.mime_type_for("page.html") == "text/html"
    assert FileTypeRouter.mime_type_for("page.htm") == "text/html"
    assert FileTypeRouter.mime_type_for("notes.txt") == "text/plain"
    assert FileTypeRouter.mime_type_for("notes.md") == "text/markdown"
    assert FileTypeRouter.mime_type_for("diagram.webp") == "image/webp"
    assert FileTypeRouter.mime_type_for("clip.mp4") == "video/mp4"
    assert FileTypeRouter.mime_type_for("clip.m4v") == "video/mp4"
    assert FileTypeRouter.mime_type_for("clip.mov") == "video/quicktime"
    assert FileTypeRouter.mime_type_for("clip.webm") == "video/webm"
    assert FileTypeRouter.mime_type_for("clip.mkv") == "video/x-matroska"
    assert FileTypeRouter.mime_type_for("track.mp3") == "audio/mpeg"
    assert FileTypeRouter.mime_type_for("track.m4a") == "audio/mp4"
    assert FileTypeRouter.mime_type_for("track.aac") == "audio/aac"
    assert FileTypeRouter.mime_type_for("track.wav") == "audio/wav"
    assert FileTypeRouter.mime_type_for("track.ogg") == "audio/ogg"
    assert FileTypeRouter.mime_type_for("track.flac") == "audio/flac"
    assert FileTypeRouter.mime_type_for("archive.unknown") == "application/octet-stream"


def test_mime_type_for_falls_back_to_mimetypes_for_unlisted_extensions(monkeypatch) -> None:
    monkeypatch.setattr(
        mimetypes,
        "guess_type",
        lambda url, strict=True: ("image/png", None) if str(url).endswith(".png") else (None, None),
    )

    assert FileTypeRouter.mime_type_for("figure.png") == "image/png"
    assert FileTypeRouter.mime_type_for("archive.unknown") == "application/octet-stream"
