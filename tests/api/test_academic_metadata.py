from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from deeptutor.api import module_routes
from deeptutor.api.router_loader import RouterLoader
from deeptutor.api.routers.auth import require_auth
from deeptutor.learning.academic_metadata import AcademicMetadata
from deeptutor.learning.course_models import CourseVocabulary


@pytest.mark.asyncio
async def test_academic_metadata_is_typed_read_only_and_uses_owned_vocabulary(monkeypatch) -> None:
    app = FastAPI()
    monkeypatch.setattr(module_routes, "module_enabled", lambda name: name == "mastery")
    module_routes.mount_module_routes(app, RouterLoader(app, lazy=True))
    app.dependency_overrides[require_auth] = lambda: None
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/api/courses/metadata")
        assert response.status_code == 200
        metadata = AcademicMetadata.model_validate(response.json())
        assert (await client.get("/api/courses/metadata")).json() == response.json()
        assert (await client.post("/api/courses/metadata")).status_code == 405
    assert [subject.value for subject in metadata.subjects] == list(CourseVocabulary.DISCIPLINES)
    assert all(subject.label for subject in metadata.subjects)
    medical = next(subject for subject in metadata.subjects if subject.value == "medical")
    assert [item.value for item in medical.sub_disciplines] == list(
        CourseVocabulary.MEDICAL_SUBTYPES
    )
    assert all(item.label for item in medical.sub_disciplines)
    assert metadata.create_subjects == list(CourseVocabulary.CREATE_DISCIPLINES)
    assert set(metadata.create_subjects) <= {subject.value for subject in metadata.subjects}
    assert metadata.mastery_thresholds.model_dump() == {
        "started_above": 0.0,
        "knowledge_point_familiar_min": 0.5,
        "module_familiar_ratio": 0.5,
        "module_mastered_ratio": 1.0,
    }
    schema = app.openapi()
    assert schema["paths"]["/api/courses/metadata"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"] == {"$ref": "#/components/schemas/AcademicMetadata"}
