# MIT-licensed project file (not derived from DeepTutor sources).
"""The question bank, the mistake notebook and the practice queue are gone; their addresses are unknown."""

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from tests.multi_user.conftest import mu_isolated_root as mu_isolated_root

pytestmark = pytest.mark.no_account


@pytest.fixture
def signed_in(mu_isolated_root, make_user):
    from deeptutor.api.main import app
    from tests._support.auth import signed_session_token

    user = make_user("question-products-user", username="question-products", role="admin")
    client = TestClient(app, raise_server_exceptions=True)
    client.headers["Authorization"] = f"Bearer {signed_session_token(user.id)}"
    return client


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/question-bank/sources"),
        ("GET", "/api/question-bank/books"),
        ("GET", "/api/question-notebook/entries"),
        ("GET", "/api/question-notebook/stats"),
        ("GET", "/api/question-notebook/practice/queue"),
        ("GET", "/api/question-notebook/practice/summary"),
        ("POST", "/api/sessions/any-session/quiz-results"),
    ],
)
def test_old_question_addresses_are_not_found(signed_in, method, path):
    assert signed_in.request(method, path, json={}).status_code == 404


def test_the_answer_judge_socket_is_gone(signed_in):
    with pytest.raises(WebSocketDisconnect):
        with signed_in.websocket_connect("/ws/questions/judge") as socket:
            socket.receive_json()


def test_the_session_list_is_still_served(signed_in):
    response = signed_in.get("/api/sessions")
    assert response.status_code == 200
