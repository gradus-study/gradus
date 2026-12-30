"""``book_toc`` — the persisted reader TOC as outline evidence.

The tool is read-only, uses the same visibility gate as ``kb_files``, and is
strictly gated to mastery outline mode.
"""

# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents._shared.tool_composition import (
    AUTO_MOUNTED_TOOLS,
    ToolMountFlags,
    compose_enabled_tools,
)
from deeptutor.capabilities.mastery.loop import MasteryLoopCapability
from deeptutor.core.errors import AccessError
from deeptutor.knowledge.toc import (
    BOOK_TOC_MAX_ROWS,
    BOOK_TOC_MAX_TITLE_CHARS,
    BookTocRenderer,
)
from deeptutor.learning.session_mode import OUTLINE, REVIEW, STUDY, SessionMode
from deeptutor.multi_user import knowledge_access
from deeptutor.multi_user.knowledge_access import KbDocumentToc
from deeptutor.tools.builtin import (
    BUILTIN_TOOL_NAMES,
    CONFIGURABLE_BUILTIN_TOOL_NAMES,
    BookTocTool,
)
from deeptutor.tools.builtin_specs import BUILTIN_TOOL_SPEC_BY_NAME


def _section(
    title: str,
    *,
    level: int = 1,
    start_page: int | None = 0,
    locator_kind: str = "page",
) -> dict[str, Any]:
    return {
        "title": title,
        "level": level,
        "start_page": start_page,
        "end_page": None if start_page is None else start_page + 2,
        "locator_kind": locator_kind,
    }


def _lookup(
    *,
    catalog: Any,
    kb_name: str = "Course",
    document: str = "lay.pdf",
) -> SimpleNamespace:
    return SimpleNamespace(kb_name=kb_name, document=document, catalog=catalog)


def _catalog(
    *sections: dict[str, Any],
    truncated: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        document=SimpleNamespace(file_name="lay.pdf"),
        sections=tuple(sections),
        truncated=truncated,
    )


def _stub_lookup(
    monkeypatch: pytest.MonkeyPatch,
    lookup: SimpleNamespace | None,
) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []

    def _resolve(kb_ref: str, document: str):
        calls.append((kb_ref, document))
        return lookup

    monkeypatch.setattr(
        "deeptutor.multi_user.knowledge_access.KbDocumentToc.resolve",
        _resolve,
        raising=False,
    )
    return calls


class _EmptyRegistry:
    @staticmethod
    def get_enabled(_selected: list[str]) -> list[Any]:
        return []


class TestRegistrationAndMounting:
    def test_tool_is_registered(self) -> None:
        assert "book_toc" in BUILTIN_TOOL_NAMES
        assert (
            BUILTIN_TOOL_SPEC_BY_NAME["book_toc"].class_path
            == "deeptutor.tools.builtin:BookTocTool"
        )

    def test_not_auto_mounted_in_plain_chat_or_configurable_builtins(self) -> None:
        assert "book_toc" not in AUTO_MOUNTED_TOOLS
        assert "book_toc" not in CONFIGURABLE_BUILTIN_TOOL_NAMES

    def test_absent_from_plain_chat_even_with_kb_attached(self) -> None:
        tools = compose_enabled_tools(
            registry=_EmptyRegistry(),
            requested_tools=[],
            optional_whitelist=[],
            mount_flags=ToolMountFlags(has_kb=True),
        )
        assert "kb_files" in tools
        assert "book_toc" not in tools

    def test_mounted_only_by_mastery_capability(self) -> None:
        assert "book_toc" in MasteryLoopCapability.owned_tools
        tools = compose_enabled_tools(
            registry=_EmptyRegistry(),
            requested_tools=[],
            optional_whitelist=[],
            mount_flags=ToolMountFlags(has_kb=True),
            capability_owned=MasteryLoopCapability.owned_tools,
        )
        assert "book_toc" in tools


class TestModeGate:
    def test_only_outline_owns_it(self) -> None:
        assert SessionMode.tool_is_allowed("book_toc", OUTLINE)
        assert not SessionMode.tool_is_allowed("book_toc", STUDY)
        assert not SessionMode.tool_is_allowed("book_toc", REVIEW)

    @pytest.mark.asyncio
    async def test_study_mode_is_refused_before_any_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _stub_lookup(monkeypatch, _lookup(catalog=_catalog(_section("Chapter 1"))))

        result = await BookTocTool().execute(
            kb_name="Course",
            doc="lay.pdf",
            _mastery_session_mode=STUDY,
        )

        assert result.success is False
        assert "outline" in result.content
        assert "mastery_mode" in result.content
        assert calls == []

    @pytest.mark.asyncio
    async def test_review_mode_is_refused_before_any_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _stub_lookup(monkeypatch, _lookup(catalog=_catalog(_section("Chapter 1"))))

        result = await BookTocTool().execute(
            kb_name="Course",
            doc="lay.pdf",
            _mastery_session_mode=REVIEW,
        )

        assert result.success is False
        assert "outline" in result.content
        assert "mastery_mode" in result.content
        assert calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mode", [None, "", "other"])
    async def test_non_mastery_or_missing_mode_is_refused_before_any_read(
        self, monkeypatch: pytest.MonkeyPatch, mode: Any
    ) -> None:
        calls = _stub_lookup(monkeypatch, _lookup(catalog=_catalog(_section("Chapter 1"))))

        kwargs: dict[str, Any] = {"kb_name": "Course", "doc": "lay.pdf"}
        if mode is not None:
            kwargs["_mastery_session_mode"] = mode
        result = await BookTocTool().execute(**kwargs)

        assert result.success is False
        assert "outline" in result.content
        assert calls == []


class TestExecute:
    @pytest.mark.asyncio
    async def test_returns_title_level_and_one_based_start_page(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = _stub_lookup(
            monkeypatch,
            _lookup(
                catalog=_catalog(
                    _section("Chapter 1: Linear equations"),
                    _section("1.1 Vectors", level=2, start_page=8),
                    _section("Summary", level=2, start_page=None, locator_kind="section"),
                )
            ),
        )

        result = await BookTocTool().execute(
            kb_name="Course",
            doc="lay.pdf",
            _mastery_session_mode=OUTLINE,
            language="en",
        )

        assert result.success is True
        assert calls == [("Course", "lay.pdf")]
        assert "- [L1] Chapter 1: Linear equations — p. 1" in result.content
        assert "  - [L2] 1.1 Vectors — p. 9" in result.content
        assert "  - [L2] Summary — section" in result.content
        assert result.metadata == {
            "kb_name": "Course",
            "doc": "lay.pdf",
            "status": "ok",
            "sections": 3,
            "shown": 3,
            "truncated": False,
            "catalog_truncated": False,
        }

    @pytest.mark.asyncio
    async def test_missing_catalogue_points_at_kb_files_and_rag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_lookup(monkeypatch, _lookup(catalog=None))

        result = await BookTocTool().execute(
            kb_name="Course", doc="lay.pdf", language="en", _mastery_session_mode=OUTLINE
        )

        assert result.success is True
        assert "No persisted table of contents" in result.content
        assert "kb_files" in result.content
        assert "rag" in result.content
        assert result.metadata["status"] == "no_toc"
        assert result.metadata["sections"] == 0

    @pytest.mark.asyncio
    async def test_inaccessible_kb_is_an_error_not_an_empty_toc(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_lookup(monkeypatch, None)

        with pytest.raises(ValueError, match="not accessible"):
            await BookTocTool().execute(
                kb_name="secret", doc="lay.pdf", _mastery_session_mode=OUTLINE
            )

    @pytest.mark.asyncio
    async def test_empty_catalogue_is_reported_as_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_lookup(monkeypatch, _lookup(catalog=_catalog()))

        result = await BookTocTool().execute(
            kb_name="Course", doc="lay.pdf", language="en", _mastery_session_mode=OUTLINE
        )

        assert "No persisted table of contents" in result.content
        assert result.metadata["status"] == "no_toc"

    @pytest.mark.asyncio
    async def test_long_catalogue_is_truncated_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sections = [
            _section(f"Section {index}", start_page=index) for index in range(BOOK_TOC_MAX_ROWS + 5)
        ]
        _stub_lookup(monkeypatch, _lookup(catalog=_catalog(*sections)))

        result = await BookTocTool().execute(
            kb_name="Course", doc="lay.pdf", language="en", _mastery_session_mode=OUTLINE
        )

        assert result.metadata["sections"] == BOOK_TOC_MAX_ROWS + 5
        assert result.metadata["shown"] == BOOK_TOC_MAX_ROWS
        assert result.metadata["truncated"] is True
        assert "[truncated" in result.content
        assert f"first {BOOK_TOC_MAX_ROWS} of {BOOK_TOC_MAX_ROWS + 5}" in result.content

    @pytest.mark.asyncio
    async def test_a_truncated_reader_catalogue_is_flagged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _stub_lookup(
            monkeypatch,
            _lookup(catalog=_catalog(_section("Chapter 1"), truncated=True)),
        )

        result = await BookTocTool().execute(
            kb_name="Course", doc="lay.pdf", language="en", _mastery_session_mode=OUTLINE
        )

        assert "already truncated" in result.content
        assert result.metadata["catalog_truncated"] is True

    @pytest.mark.asyncio
    async def test_missing_doc_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="explicit doc"):
            await BookTocTool().execute(
                kb_name="Course", doc="  ", _mastery_session_mode=OUTLINE
            )

    def test_long_title_and_total_chars_are_bounded(self) -> None:
        long_title = "A" * (BOOK_TOC_MAX_TITLE_CHARS + 50)
        catalog = _catalog(
            _section(long_title, start_page=0),
            *[_section(f"Chapter {i} " + "x" * 60, start_page=i) for i in range(1, 30)],
        )
        content, metadata = BookTocRenderer.render_book_toc(
            catalog,
            kb_name="Course",
            document="lay.pdf",
            language="en",
            max_chars=500,
        )
        first_row = content.splitlines()[1]
        assert "…" in first_row
        assert "A" * (BOOK_TOC_MAX_TITLE_CHARS + 1) not in first_row
        assert len(content) <= 500
        assert metadata["truncated"] is True
        assert metadata["shown"] < metadata["sections"]


def test_resolver_fails_closed_when_the_kb_is_inaccessible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _deny(*_args: Any, **_kwargs: Any):
        raise AccessError(403, "not assigned")

    monkeypatch.setattr(knowledge_access, "resolve_kb", _deny)

    assert KbDocumentToc.resolve("secret", "lay.pdf") is None


def test_resolver_reads_the_already_persisted_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The access check stays read-only and the catalogue is never rebuilt."""
    from deeptutor.services.rag.pipelines.library_search.book_catalog import (
        TreeCatalogBuilder,
    )

    resource = SimpleNamespace(name="Course", base_dir=Path("/tmp/course"))
    calls: list[tuple[str, bool]] = []
    read: list[tuple[Any, str]] = []
    catalog = _catalog(_section("Chapter 1"))

    def _resolve(kb_ref: str, *, require_write: bool):
        calls.append((kb_ref, require_write))
        return resource

    def _cached(seen_resource: Any, document: str):
        read.append((seen_resource, document))
        return catalog

    monkeypatch.setattr(knowledge_access, "resolve_kb", _resolve)
    monkeypatch.setattr(TreeCatalogBuilder, "cached_document_sections", _cached)

    lookup = KbDocumentToc.resolve("Course", "lay.pdf")

    assert calls == [("Course", False)]
    assert read == [(resource, "lay.pdf")]
    assert lookup is not None
    assert lookup.kb_name == "Course"
    assert lookup.document == "lay.pdf"
    assert lookup.catalog is catalog
