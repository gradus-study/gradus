# Modified by the Gradus project, 2026.
from __future__ import annotations

import zipfile

import pytest

from deeptutor.services.parsing.engines import factory
from deeptutor.services.parsing.types import ParserError
from tests.docx_math_fixture import (
    EXPECTED_EQUATION_PARAGRAPHS,
    native_equation_docx_bytes,
)


def test_known_engines() -> None:
    assert factory.KNOWN_ENGINES == {"text_only"}


def test_list_engines_reports_metadata_and_availability() -> None:
    engines = {entry["id"]: entry for entry in factory.list_engines()}
    assert set(engines) == {"text_only"}
    assert engines["text_only"]["available"] is True
    assert engines["text_only"]["needs_local_models"] is False


def test_get_parser_unknown_raises() -> None:
    with pytest.raises(ParserError):
        factory.get_parser("nope")


def test_text_only_parser_extracts_docx_text(tmp_path) -> None:
    parser = factory.get_parser("text_only")
    assert type(factory.get_parser("text-only")) is type(parser)
    docx = tmp_path / "lesson.docx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr(
            "word/document.xml",
            """
            <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
              <w:body>
                <w:p><w:r><w:t>Hello DeepTutor</w:t></w:r></w:p>
              </w:body>
            </w:document>
            """.strip(),
        )

    workdir = tmp_path / "parsed"
    workdir.mkdir()
    parser.parse(docx, workdir, config={})

    assert (workdir / "lesson.md").read_text(encoding="utf-8") == "Hello DeepTutor"


def test_text_only_parser_preserves_native_word_equations(tmp_path) -> None:
    parser = factory.get_parser("text_only")
    docx = tmp_path / "equations.docx"
    docx.write_bytes(native_equation_docx_bytes())
    workdir = tmp_path / "parsed"
    workdir.mkdir()

    parser.parse(docx, workdir, config={})

    markdown = (workdir / "equations.md").read_text(encoding="utf-8")
    assert markdown == "\n\n".join(EXPECTED_EQUATION_PARAGRAPHS)
    assert "Fraction: 12 + 13." not in markdown


def test_text_only_parser_converts_bibtex_to_structured_markdown(tmp_path) -> None:
    parser = factory.get_parser("text_only")
    source = tmp_path / "references.bib"
    source.write_text(
        "@article{sample2020,\n"
        "  author = {Doe, Jane},\n"
        "  title = {Readable References},\n"
        "  year = {2020},\n"
        "  abstract = {A clean summary.}\n"
        "}\n",
        encoding="utf-8",
    )
    workdir = tmp_path / "parsed"
    workdir.mkdir()

    parser.parse(source, workdir, config={})

    markdown = (workdir / "references.md").read_text(encoding="utf-8")
    assert "## 1. Readable References" in markdown
    assert "**Authors:** Jane Doe" in markdown
    assert "A clean summary." in markdown
    assert "@article" not in markdown
