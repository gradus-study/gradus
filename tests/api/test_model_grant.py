# MIT-licensed project file (not derived from DeepTutor sources).
"""An account without a model grant never runs on the site's models."""

import asyncio
import json
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import courses, mastery_path, quiz_judge
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.services.auth import create_token
from tests._knowledge_router_import import import_knowledge_router

pytestmark = pytest.mark.real_llm_resolver
PATHS = "/api/mastery-paths"
JUDGE = {"question": "1+1?", "user_answer": "2", "language": "en"}
INTERNAL = "http://models.internal/v1"
MODULES = [
    {
        "id": "m1",
        "name": "Vectors",
        "order": 0,
        "knowledge_points": [
            {
                "id": "k1",
                "name": "Bases",
                "type": "concept",
                "learning_objective": "Explain a basis in your own words.",
            }
        ],
    }
]


@pytest.fixture
def site(make_user, monkeypatch, mu_isolated_root):
    from deeptutor.learning import outline_classifier, topic_generation
    from deeptutor.multi_user.paths import get_admin_path_service
    from deeptutor.services import llm
    from deeptutor.services.config.model_catalog import ModelCatalogService
    from deeptutor.services.llm.config import clear_llm_config_cache, get_llm_config
    from tests.casdoor_fake import load_grant, save_grant

    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in ("alice", "bob", "operator")
    }
    ModelCatalogService.get_instance(
        get_admin_path_service().get_settings_file("model_catalog")
    ).save(
        {
            "version": 1,
            "services": {
                "llm": {
                    "active_profile_id": "p1",
                    "active_model_id": "m1",
                    "profiles": [
                        {
                            "id": "p1",
                            "name": "Site",
                            "binding": "openai",
                            "base_url": INTERNAL,
                            "api_key": "site-model-key",
                            "models": [
                                {"id": "m1", "name": "One", "model": "one"},
                                {"id": "m2", "name": "Two", "model": "two"},
                            ],
                        }
                    ],
                }
            },
        }
    )
    clear_llm_config_cache()
    grant = load_grant(users["bob"].id)
    grant["models"]["llm"] = [{"profile_id": "p1", "model_ids": ["m2"]}]
    save_grant(users["bob"].id, grant)

    used = []
    state = SimpleNamespace(fail=False)

    def record():
        used.append(get_llm_config().model)
        if state.fail:
            raise RuntimeError(f"connection to {INTERNAL} refused")

    async def complete(**kwargs):
        record()
        return json.dumps({"nodes": []})

    async def stream(**kwargs):
        record()
        yield "Correct"

    monkeypatch.setattr(quiz_judge, "llm_stream", stream)
    monkeypatch.setattr(topic_generation, "complete", complete)
    monkeypatch.setattr(outline_classifier, "complete", complete)
    monkeypatch.setattr(llm, "complete", complete)

    app = FastAPI()
    app.include_router(quiz_judge.router, prefix="/ws")
    app.include_router(mastery_path.router, prefix=PATHS, dependencies=[Depends(require_auth)])
    app.include_router(courses.router, prefix="/api/courses", dependencies=[Depends(require_auth)])
    app.include_router(
        import_knowledge_router().router, prefix="/api", dependencies=[Depends(require_auth)]
    )

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    clients = {
        name: TestClient(
            app,
            headers={"Authorization": f"Bearer {token}"},
            cookies={"dt_token": token},
            raise_server_exceptions=False,
        )
        for name, user in users.items()
        for token in [create_token(name, user.role, user.id)]
    }
    yield SimpleNamespace(clients=clients, users=users, used=used, state=state)
    clear_llm_config_cache()


def _judge(client):
    frames = []
    with client.websocket_connect("/ws/questions/judge") as ws:
        ws.send_json(JUDGE)
        while not frames or frames[-1]["type"] not in {"done", "error"}:
            frames.append(ws.receive_json())
    return frames


EXPECTED = [("bob", ["two"]), ("operator", ["one"])]


def test_the_judge_needs_a_grant(site):
    frames = _judge(site.clients["alice"])
    assert [frame["type"] for frame in frames] == ["error"]
    assert "administrator" in frames[0]["content"]
    assert site.used == []


@pytest.mark.parametrize(("name", "models"), EXPECTED)
def test_the_judge_runs_on_the_granted_model(site, name, models):
    assert _judge(site.clients[name])[-1] == {"type": "done"}
    assert site.used == models


def test_a_judge_failure_hides_the_model_address(site):
    site.state.fail = True
    last = _judge(site.clients["bob"])[-1]
    assert last["type"] == "error" and "internal" not in last["content"]


def _draft(client):
    return client.post(f"{PATHS}/topics/draft", json={"name": "Algebra", "goal": "Learn"})


def test_drafting_a_route_needs_a_grant(site):
    response = _draft(site.clients["alice"])
    assert response.status_code == 403
    assert "administrator" in response.json()["detail"]
    assert site.used == []


@pytest.mark.parametrize(("name", "models"), EXPECTED)
def test_drafting_a_route_runs_on_the_granted_model(site, name, models):
    assert _draft(site.clients[name]).status_code == 502  # the fake reply is no route
    assert set(site.used) == set(models)


def test_a_draft_failure_hides_the_model_address(site):
    site.state.fail = True
    response = _draft(site.clients["bob"])
    assert response.status_code == 502
    assert "internal" not in response.text


SAVES = {
    "import": (
        f"{PATHS}/progress/b1/import-from-book",
        {"chapters": [{"title": "One", "knowledge_points": ["Bases"]}]},
    ),
    "init": (f"{PATHS}/progress/b1/init-modules", {"modules": MODULES}),
    "create": (f"{PATHS}/topics", {"goal": "Learn algebra", "modules": MODULES}),
}


@pytest.mark.parametrize("save", SAVES)
@pytest.mark.parametrize(("name", "models"), [("alice", []), *EXPECTED])
def test_saving_an_outline_works_without_a_grant_but_calls_no_model(site, save, name, models):
    url, body = SAVES[save]
    response = site.clients[name].post(url, json=body)
    assert response.status_code == 200, response.text
    assert set(site.used) == set(models)


@pytest.mark.parametrize(("name", "models"), [("alice", []), *EXPECTED])
def test_course_names_are_suggested_only_with_a_grant(site, name, models):
    from deeptutor.access.account import account_context
    from deeptutor.learning.course_binding import CourseNameSuggester

    with account_context(site.users[name].id):
        asyncio.run(CourseNameSuggester().suggest("I want to learn algebra"))
    assert site.used == models


@pytest.fixture
def articles(site, monkeypatch):
    """Search a Kiwix library with query rewriting on; return the query the library received."""
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import current_kb_manager
    from deeptutor.services import llm
    from deeptutor.services.config import get_runtime_settings_service
    from deeptutor.services.llm.config import get_llm_config
    from deeptutor.services.rag.pipelines.kiwix.client import KiwixClient

    queries = []

    async def complete(prompt, *, model=None, **kwargs):
        site.used.append(model or get_llm_config().model)
        return "rewritten"

    async def search(self, query, **kwargs):
        queries.append(query)
        return []

    monkeypatch.setattr(llm, "complete", complete)
    monkeypatch.setattr(KiwixClient, "search", search)
    service = type(get_runtime_settings_service())

    def run(name, **settings):
        monkeypatch.setattr(
            service, "load_query_rewrite", lambda self, **_: {"enabled": True, **settings}
        )
        with account_context(site.users[name].id):
            manager = current_kb_manager()
            (manager.base_dir / "wiki").mkdir(parents=True, exist_ok=True)
            manager.config.setdefault("knowledge_bases", {})["wiki"] = {
                "type": "kiwix",
                "rag_provider": "kiwix",
                "server_url": "http://wiki.example.com",
                "zim_name": "wiki",
            }
            manager._save_config()
        response = site.clients[name].get(
            "/api/knowledge-bases/kiwix-articles", params={"kb_ref": "wiki", "q": "a basis"}
        )
        assert response.status_code == 200, response.text
        return queries

    return run


def test_article_search_without_a_grant_keeps_the_query(site, articles):
    assert articles("alice") == ["a basis"]
    assert site.used == []


@pytest.mark.parametrize(("name", "models"), EXPECTED)
def test_article_search_is_rewritten_by_the_granted_model(site, articles, name, models):
    assert articles(name) == ["rewritten"]
    assert site.used == models


@pytest.mark.parametrize(("name", "used"), [("alice", []), ("bob", ["two"]), ("operator", ["r"])])
def test_the_configured_rewrite_model_is_not_a_grant(site, articles, name, used):
    articles(name, model="r")
    assert site.used == used


@pytest.mark.parametrize(("name", "models"), [("alice", []), *EXPECTED])
def test_scheduled_turns_need_a_grant(site, monkeypatch, name, models):
    from deeptutor.access.account import account_context
    from deeptutor.core.stream import StreamEvent, StreamEventType
    from deeptutor.services.cron.executor import execute_job
    from deeptutor.services.cron.service import CronJob, CronOwner, CronSchedule
    from deeptutor.services.llm.config import get_llm_config
    from deeptutor.services.session import get_sqlite_session_store

    async def execute(context):
        site.used.append(get_llm_config().model)
        yield StreamEvent(type=StreamEventType.RESULT, source="chat", metadata={"response": "Hi"})

    monkeypatch.setattr(
        "deeptutor.runtime.turn_engine.get_turn_engine", lambda: SimpleNamespace(execute=execute)
    )
    user = site.users[name]

    async def run():
        with account_context(user.id):
            session = await get_sqlite_session_store().ensure_session(None)
        return await execute_job(
            CronJob(
                id="job",
                name="Reminder",
                message="Study",
                schedule=CronSchedule(kind="every", every_seconds=60),
                owner=CronOwner(kind="chat", user_id=user.id, session_id=session["id"]),
            )
        )

    status, error = asyncio.run(run())
    assert site.used == models
    if models:
        assert (status, error) == ("ok", None)
    else:
        assert status == "error" and "administrator" in error
