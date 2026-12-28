# Modified by the Gradus project, 2026.
"""Tests for FileTypeRouter classification and helper methods."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.utils.file_types import (
    DocumentType,
    FileTypeRouter,
)


class TestExtensionClassification:
    @pytest.mark.parametrize(
        "filename, expected",
        [
            ("doc.pdf", DocumentType.PDF),
            ("DOC.PDF", DocumentType.PDF),  # case-insensitive
            ("notes.md", DocumentType.TEXT),
            ("readme.MARKDOWN", DocumentType.TEXT),
            ("data.json", DocumentType.TEXT),
            ("references.bib", DocumentType.TEXT),
            ("REFERENCES.BIB", DocumentType.TEXT),
            ("script.py", DocumentType.TEXT),
            ("config.yaml", DocumentType.TEXT),
            ("paper.docx", DocumentType.DOCX),
            ("sheet.xlsx", DocumentType.SPREADSHEET),
            ("deck.pptx", DocumentType.PRESENTATION),
            ("book.epub", DocumentType.EPUB),
            ("BOOK.EPUB", DocumentType.EPUB),
            ("photo.png", DocumentType.IMAGE),
            ("letter.eml", DocumentType.UNKNOWN),
            ("slides.odp", DocumentType.UNKNOWN),
            ("recording.mp3", DocumentType.UNKNOWN),
            ("bundle.tar.gz", DocumentType.UNKNOWN),
            ("document.dclg.xml", DocumentType.TEXT),
            ("notebook.ipynb", DocumentType.UNKNOWN),
            # No reader for .cbz/.mobi/.oxps is installed.
            ("comic.cbz", DocumentType.UNKNOWN),
            ("presentation.key", DocumentType.UNKNOWN),
            ("diagram.vsdx", DocumentType.UNKNOWN),
            ("database.sqlite3", DocumentType.UNKNOWN),
        ],
    )
    def test_known_extensions(self, filename: str, expected: DocumentType) -> None:
        assert FileTypeRouter.get_document_type(filename) == expected


class TestUnknownExtensionFallback:
    def test_unknown_extension_with_text_content_is_text(self, tmp_path: Path) -> None:
        path = tmp_path / "data.weirdext"
        path.write_text("hello world", encoding="utf-8")
        assert FileTypeRouter.get_document_type(str(path)) == DocumentType.TEXT

    def test_unknown_extension_with_binary_content_is_unknown(self, tmp_path: Path) -> None:
        path = tmp_path / "blob.bin"
        path.write_bytes(b"\x00\x01\x02\xff")
        assert FileTypeRouter.get_document_type(str(path)) == DocumentType.UNKNOWN

    def test_unbounded_active_parser_receives_unknown_binary(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        path = tmp_path / "blob.vendor-format"
        path.write_bytes(b"\x00\x01\x02\xff")
        monkeypatch.setattr(
            FileTypeRouter, "active_parser_accepts_any_format", classmethod(lambda cls: True)
        )

        assert FileTypeRouter.get_document_type(str(path)) == DocumentType.DOCUMENT
        assert FileTypeRouter.has_supported_extension(path) is True


class TestClassifyFiles:
    def test_routes_pdf_to_parser_text_to_text(self, tmp_path: Path) -> None:
        pdf = tmp_path / "a.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        docx = tmp_path / "a.docx"
        docx.write_bytes(b"PK\x03\x04")
        xlsx = tmp_path / "a.xlsx"
        xlsx.write_bytes(b"PK\x03\x04")
        pptx = tmp_path / "a.pptx"
        pptx.write_bytes(b"PK\x03\x04")
        epub = tmp_path / "a.epub"
        epub.write_bytes(b"PK\x03\x04")
        txt = tmp_path / "a.txt"
        txt.write_text("hi")
        png = tmp_path / "a.png"
        png.write_bytes(b"\x89PNG\r\n")

        cls = FileTypeRouter.classify_files(
            [str(pdf), str(docx), str(xlsx), str(pptx), str(epub), str(txt), str(png)]
        )
        assert cls.parser_files == [str(pdf), str(docx), str(xlsx), str(pptx), str(epub)]
        assert cls.text_files == [str(txt)]
        assert cls.image_files == [str(png)]
        assert cls.unsupported == []

    def test_empty_input_yields_empty_groups(self) -> None:
        cls = FileTypeRouter.classify_files([])
        assert cls.parser_files == []
        assert cls.text_files == []
        assert cls.image_files == []
        assert cls.unsupported == []


class TestSupportedExtensions:
    def test_get_supported_extensions_covers_pdf_and_text(self) -> None:
        exts = FileTypeRouter.get_supported_extensions()
        assert ".pdf" in exts
        assert ".docx" in exts
        assert ".xlsx" in exts
        assert ".pptx" in exts
        assert ".md" in exts
        assert ".txt" in exts
        assert ".epub" in exts
        assert ".png" in exts
        assert ".pages" not in exts
        assert ".mp4" not in exts
        assert ".dclg.xml" not in exts
        assert ".tar.gz" not in exts
        # Retired adapters no longer contribute format declarations.
        assert ".ipynb" not in exts
        assert ".cbz" not in exts and ".mobi" not in exts
        assert ".key" not in exts
        assert ".vsdx" not in exts
        assert ".sqlite3" not in exts

    def test_collect_supported_files_is_case_insensitive(self, tmp_path: Path) -> None:
        tmp_path = tmp_path / "inputs"
        tmp_path.mkdir()
        lower = tmp_path / "notes.md"
        lower.write_text("notes", encoding="utf-8")
        upper = tmp_path / "REPORT.PDF"
        upper.write_bytes(b"%PDF-1.4")
        nested = tmp_path / "nested"
        nested.mkdir()
        nested_upper = nested / "README.MD"
        nested_upper.write_text("nested", encoding="utf-8")
        deck = tmp_path / "DECK.PPTX"
        deck.write_bytes(b"PK\x03\x04")
        image = tmp_path / "image.PNG"
        image.write_bytes(b"\x89PNG\r\n")

        assert [path.name for path in FileTypeRouter.collect_supported_files(tmp_path)] == [
            "DECK.PPTX",
            "image.PNG",
            "notes.md",
            "REPORT.PDF",
        ]
        assert [
            path.name for path in FileTypeRouter.collect_supported_files(tmp_path, recursive=True)
        ] == ["DECK.PPTX", "image.PNG", "README.MD", "notes.md", "REPORT.PDF"]

    def test_collect_supported_files_delegates_unknown_suffixes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        custom = tmp_path / "document.vendor-format"
        custom.write_bytes(b"\x00vendor")
        monkeypatch.setattr(
            FileTypeRouter, "active_parser_accepts_any_format", classmethod(lambda cls: True)
        )

        assert FileTypeRouter.collect_supported_files(tmp_path) == [custom]
