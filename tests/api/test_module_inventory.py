"""HTTP behavior of the module inventory endpoint."""

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import auth, modules
from tests._support.auth import signed_session_token


def test_source_deployment_reports_mastery_as_installed_and_enabled(make_user):
    user = make_user("module-admin", username="module-admin", role="admin")
    app = FastAPI()
    app.include_router(
        modules.router,
        prefix="/api/modules",
        dependencies=[Depends(auth.require_auth)],
    )
    headers = {"Authorization": f"Bearer {signed_session_token(user.id)}"}

    with TestClient(app) as client:
        response = client.get("/api/modules", headers=headers)

    assert response.status_code == 200
    mastery = next(row for row in response.json()["modules"] if row["id"] == "mastery")
    assert mastery["installed"] is True
    assert mastery["enabled"] is True
