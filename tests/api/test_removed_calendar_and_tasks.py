# MIT-licensed project file (not derived from DeepTutor sources).
"""The calendar, the task board and scheduled tasks are gone; their addresses are unknown."""

from fastapi.testclient import TestClient
import pytest

from deeptutor.tools.builtin import BUILTIN_TOOL_NAMES
from tests.multi_user.conftest import mu_isolated_root as mu_isolated_root

pytestmark = pytest.mark.no_account


@pytest.fixture
def signed_in(mu_isolated_root, make_user):
    from deeptutor.api.main import app
    from tests._support.auth import signed_session_token

    user = make_user("calendar-user", username="calendar-user", role="admin")
    client = TestClient(app, raise_server_exceptions=True)
    client.headers["Authorization"] = f"Bearer {signed_session_token(user.id)}"
    return client


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/calendar/calendars"),
        ("GET", "/api/calendar/export.ics"),
        ("POST", "/api/calendar/calendars"),
        ("GET", "/api/task-board"),
        ("GET", "/api/task-board/events"),
        ("GET", "/api/visualizers/list"),
        ("GET", "/api/visualizers/anything"),
        ("POST", "/api/visualizers/anything/enable"),
        ("POST", "/api/visualizers/import"),
        ("DELETE", "/api/visualizers/anything"),
    ],
)
def test_removed_feature_addresses_are_not_found(signed_in, method, path):
    assert signed_in.request(method, path, json={}).status_code == 404


def test_the_agent_is_not_offered_scheduled_tasks():
    assert "cron" not in BUILTIN_TOOL_NAMES
