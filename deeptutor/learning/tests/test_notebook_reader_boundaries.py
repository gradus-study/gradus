"""Favorites must not become course materials or model discovery tools."""

from fastapi import HTTPException
import pytest

from deeptutor.api.routers import dashboard, mastery_path
from deeptutor.learning.models import TopicSource, TopicSourceKind
from deeptutor.learning.topic_generation import _source_payload, ground_topic_sources
from deeptutor.tools.builtin import BUILTIN_TOOL_NAMES


def test_favorites_readers_and_generation_route_are_not_registered() -> None:
    assert {"list_notebook", "list_favorites", "save_favorite"}.isdisjoint(BUILTIN_TOOL_NAMES)
    assert all(
        not route.path.endswith("/generate-from-notebook") for route in mastery_path.router.routes
    )


@pytest.mark.asyncio
async def test_course_source_library_does_not_read_favorites(monkeypatch) -> None:
    with pytest.raises(HTTPException) as exc:
        await dashboard.get_source_library("notebooks")
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_dashboard_practice_survives_favorites_removal(monkeypatch) -> None:
    from deeptutor.learning.notebook_library import NotebookLibrary

    async def practice_rows(self):
        return [{"id": 17, "question": "Historical practice question"}]

    async def rows(reader):
        return await reader()

    monkeypatch.setattr("deeptutor.modules.catalog.module_enabled", lambda name: name == "questions")
    monkeypatch.setattr(NotebookLibrary, "notebook_navigation", practice_rows)
    monkeypatch.setattr(dashboard, "_workspace_rows", rows)

    result = await dashboard.get_learning_index()
    assert result["sources"]["practice"] == [
        {"id": 17, "question": "Historical practice question"}
    ]
    assert result["failed"] == []


@pytest.mark.asyncio
async def test_saved_bookmark_excerpts_never_reach_outline_prompts(monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("Bookmarks must not be grounded as course sources")

    monkeypatch.setattr(
        "deeptutor.learning.topic_generation._ground_knowledge_base_source", forbidden
    )
    bookmark = TopicSource(
        id="saved-bookmark",
        kind=TopicSourceKind.NOTEBOOK,
        source_id="private",
        label="Private bookmark",
        excerpt="Private text",
        metadata={"documents": ["private.pdf"]},
    )
    sources = await ground_topic_sources(name="Course", goal="Learn", sources=[bookmark])
    assert sources == []
    assert _source_payload(sources) == []
