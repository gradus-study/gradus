"""Local sign-in setup: what it refuses, what it generates and what it leaves alone."""

import json
from pathlib import Path
import stat

import httpx
import pytest
import yaml

from scripts import dev_setup

REPO = Path(__file__).resolve().parents[2]
PORTS = {"casdoor_port": 8002, "web_port": 3782, "api_port": 8001}


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """A checkout holding only the templates, in a shell without any Casdoor settings."""
    for name in dev_setup.settings(tmp_path, {}, **PORTS):
        monkeypatch.delenv(name, raising=False)
    target = tmp_path / dev_setup.LOCAL / "casdoor/init_data.template.json"
    target.parent.mkdir(parents=True)
    target.write_text((REPO / dev_setup.LOCAL / "casdoor/init_data.template.json").read_text())
    return tmp_path


@pytest.fixture
def started(checkout, monkeypatch):
    """Record the steps that reach outside this process instead of running them."""
    steps = []
    monkeypatch.setattr(dev_setup, "start_casdoor", lambda *_: steps.append("start"))
    monkeypatch.setattr(dev_setup, "read_account_id", lambda _: "casdoor-id")
    monkeypatch.setattr(dev_setup, "grant_defaults", lambda _: steps.append("grant"))
    monkeypatch.setattr(dev_setup, "record_account", lambda uid: steps.append(uid))
    # set_up exports its settings for the app modules; undo that after the test.
    monkeypatch.setattr(dev_setup.os, "environ", dict(dev_setup.os.environ))
    monkeypatch.setattr(dev_setup.sys, "path", list(dev_setup.sys.path))
    return steps


@pytest.mark.parametrize("name", ["CASDOOR_PUBLIC_URL", "CASDOOR_INTERNAL_URL"])
@pytest.mark.parametrize(
    "address", ["https://auth.example", "http://casdoor:8000", "http://localhost:18000"]
)
def test_an_address_set_in_the_shell_stops_everything(
    checkout, started, monkeypatch, name, address
):
    monkeypatch.setitem(dev_setup.os.environ, name, address)
    with pytest.raises(dev_setup.SetupError, match=name):
        dev_setup.set_up(checkout, **PORTS)
    assert started == []
    assert not (checkout / ".env.local").exists()
    assert not (checkout / ".local").exists()


@pytest.mark.parametrize("name", ["CASDOOR_PUBLIC_URL", "CASDOOR_INTERNAL_URL"])
def test_an_address_set_in_the_settings_file_stops_everything(checkout, started, name):
    (checkout / ".env.local").write_text(f"{name}=https://auth.example\n")
    with pytest.raises(dev_setup.SetupError, match=name):
        dev_setup.set_up(checkout, **PORTS)
    assert started == []
    assert (checkout / ".env.local").read_text() == f"{name}=https://auth.example\n"


def test_the_command_reports_a_refusal_without_a_traceback(monkeypatch, capsys):
    monkeypatch.setenv("CASDOOR_PUBLIC_URL", "https://auth.example")
    monkeypatch.setattr(dev_setup, "start_casdoor", lambda *_: pytest.fail("must not start"))
    assert dev_setup.main([]) == 1
    assert "CASDOOR_PUBLIC_URL" in capsys.readouterr().err


def test_a_data_directory_with_other_accounts_is_refused(checkout, started):
    real = checkout / "real data"
    users = real / "data/system/auth/users.json"
    users.parent.mkdir(parents=True)
    users.write_text('{"alice": {"id": "real-id"}}')
    (checkout / ".env.local").write_text(f"DEEPTUTOR_HOME='{real}'\n")
    with pytest.raises(dev_setup.SetupError, match="other accounts"):
        dev_setup.set_up(checkout, **PORTS)
    assert started == []
    assert users.read_text() == '{"alice": {"id": "real-id"}}'


def test_secrets_are_generated_per_machine_and_private(checkout, started):
    values = dev_setup.set_up(checkout, **PORTS)
    assert started == ["start", "grant", "casdoor-id"]
    other = dev_setup.settings(checkout, {}, **PORTS)
    secret = [name for name in values if name.endswith(("SECRET", "PASSWORD", "KEY"))]
    assert len(secret) == 6
    for name in secret:
        assert len(values[name]) >= 16
        assert values[name] != other[name]
    for path in (".env.local", ".local/dev/casdoor/init_data.json"):
        assert stat.S_IMODE((checkout / path).stat().st_mode) == 0o600
    assert Path(values["DEEPTUTOR_HOME"]) == checkout / ".local/dev/home"


def test_running_again_keeps_secrets_ports_and_added_lines(checkout, started, monkeypatch):
    first = dev_setup.set_up(checkout, **PORTS)
    env_file = checkout / ".env.local"
    env_file.write_text(env_file.read_text() + "MY_MODEL_KEY='a b'  # mine\n")
    before = env_file.read_text()
    second = dev_setup.set_up(checkout, casdoor_port=9000, web_port=9001, api_port=9002)
    assert second == first | {"MY_MODEL_KEY": "a b"}
    assert env_file.read_text() == before


def test_the_account_record_takes_the_id_casdoor_assigned(tmp_path, monkeypatch):
    from deeptutor.multi_user import identity

    monkeypatch.setattr(identity, "USERS_FILE", tmp_path / "auth/users.json")
    identity.UserRegistryCache.invalidate()
    try:
        dev_setup.record_account("casdoor-id")
        dev_setup.record_account("casdoor-id")
        username, record = identity.get_user_by_id("casdoor-id")
        assert (username, record["role"]) == ("dev", "admin")
        with pytest.raises(dev_setup.SetupError, match="earlier"):
            dev_setup.record_account("another-id")
    finally:
        identity.UserRegistryCache.invalidate()


def test_the_id_is_read_back_once_casdoor_answers(checkout, monkeypatch):
    values = dev_setup.settings(checkout, {}, **PORTS)
    answers = [
        httpx.ConnectError("starting"),
        httpx.Response(200, json={"status": "ok", "data": None}),
        httpx.Response(200, json={"status": "ok", "data": {"id": "casdoor-id"}}),
    ]

    def get(url, **_):
        assert url.startswith("http://127.0.0.1:8002/")
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(dev_setup.time, "sleep", lambda _: None)
    assert dev_setup.read_account_id(values) == "casdoor-id"


def test_imported_objects_match_the_settings(checkout):
    values = dev_setup.settings(checkout, {}, **PORTS)
    template = (REPO / dev_setup.LOCAL / "casdoor/init_data.template.json").read_text()
    data = json.loads(dev_setup.render_init_data(template, values))
    app, provision = data["applications"]
    assert app["clientSecret"] == values["CASDOOR_CLIENT_SECRET"]
    assert provision["clientSecret"] == values["CASDOOR_PROVISION_CLIENT_SECRET"]
    assert app["grantTypes"] == ["authorization_code"] and not app["enableSignUp"]
    # Unanchored, these patterns would also accept an address that merely contains them.
    assert all(uri.startswith("^http://localhost:3782/") for uri in app["redirectUris"])
    assert all(uri.endswith("callback$") for uri in app["redirectUris"])
    assert data["users"][0]["isAdmin"] is False


def test_casdoor_listens_on_this_machine_only_and_no_secret_is_committed():
    service = yaml.safe_load((REPO / dev_setup.LOCAL / "compose.yaml").read_text())["services"][
        "casdoor"
    ]
    assert [port.split(":")[0] for port in service["ports"]] == ["127.0.0.1"]
    assert service["environment"]["initAdminPassword"].startswith("${CASDOOR_INIT_ADMIN_PASSWORD:?")
    template = json.loads((REPO / dev_setup.LOCAL / "casdoor/init_data.template.json").read_text())
    committed = [
        app[key] for app in template["applications"] for key in ("clientId", "clientSecret")
    ]
    committed += [user["password"] for user in template["users"]]
    assert all(value.startswith("${") and value.endswith("}") for value in committed)
