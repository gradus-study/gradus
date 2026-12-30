"""Account-owned 关于我 validation, persistence and change notification."""

from __future__ import annotations

import json

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.about_me_v1_contract import AboutMeResponse
from deeptutor.multi_user.about_me import AboutMe
from deeptutor.multi_user.identity import (
    AboutMeReplaceResult,
    get_about_me,
    load_users,
    replace_about_me_if_unchanged,
    save_user,
    set_about_me,
)

EMPTY = {"address": "", "free_text": ""}
WRITTEN = {"address": "小林", "free_text": "  我学数学。\n喜欢先看定义。  "}


@pytest.mark.parametrize(
    "patch",
    [
        {"address": " 前空白"},
        {"address": "后空白 "},
        {"address": "x" * 41},
        *[{"address": f"a{separator}b"} for separator in "\n\r\v\f\x85\u2028\u2029"],
        {"address": "\t"},
        {"address": 1},
        {"free_text": "字" * 2001},
        {"free_text": None},
        {"draft": "not saved"},
        {"preferences": ["not confirmed"]},
    ],
)
def test_account_and_wire_reject_the_same_invalid_values(patch):
    value = {**WRITTEN, **patch}
    with pytest.raises(ValidationError):
        AboutMe.model_validate(value)
    with pytest.raises(ValidationError):
        AboutMeResponse.model_validate({"schema_version": "dt.about_me.v1", **value})


@pytest.mark.parametrize(
    "value", [EMPTY, WRITTEN, {"address": "字" * 40, "free_text": "🙂" * 2000}]
)
def test_valid_values_are_passed_whole_and_unedited(value):
    assert AboutMe.model_validate(value).model_dump() == value
    response = AboutMeResponse.model_validate({"schema_version": "dt.about_me.v1", **value})
    assert response.model_dump(exclude={"schema_version"}) == value


def test_saved_value_survives_account_updates_and_can_be_cleared(mu_isolated_root):
    save_user("root", "unused", role="admin")
    save_user("student", "unused")
    assert get_about_me("student") == EMPTY
    assert get_about_me("missing") is None
    assert set_about_me("missing", WRITTEN) is None
    assert set_about_me("student", WRITTEN) == WRITTEN
    save_user("student", "new-password-hash")
    assert get_about_me("student") == WRITTEN
    assert load_users()["student"]["about_me"] == WRITTEN
    assert set_about_me("student", EMPTY) == EMPTY
    assert get_about_me("student") == EMPTY
    assert get_about_me("root") == EMPTY


def test_old_account_data_is_ignored_without_migration(mu_isolated_root):
    from deeptutor.multi_user import identity

    old_key = "learner_profile"
    record = {"id": "u_old", "hash": "unused", "role": "user", old_key: {"age": 8}}
    identity.atomic_write_text(identity.USERS_FILE, json.dumps({"old": record}))
    assert old_key not in load_users()["old"]
    assert get_about_me("old") == EMPTY
    # The existing registry canonicalization may discard unknown keys on an ordinary read.
    set_about_me("old", WRITTEN)
    assert old_key not in identity.USERS_FILE.read_text()


def test_invalid_stored_about_me_does_not_block_accounts(mu_isolated_root, caplog):
    from deeptutor.multi_user import identity

    bad = save_user("private-login-name", "unused")
    good = save_user("other", "unused")
    set_about_me("other", WRITTEN)
    users = load_users()
    users["private-login-name"]["about_me"] = {
        "address": "PRIVATE-ADDRESS ",
        "free_text": "PRIVATE-FREE-TEXT",
    }
    identity._write_users(users)

    loaded = load_users()
    assert loaded["private-login-name"]["id"] == bad["id"]
    assert "about_me" not in loaded["private-login-name"]
    assert get_about_me("private-login-name") == EMPTY
    assert loaded["other"]["id"] == good["id"]
    assert get_about_me("other") == WRITTEN
    assert "about_me" not in json.loads(identity.USERS_FILE.read_text())["private-login-name"]
    save_user("private-login-name", "replacement-hash")
    assert get_about_me("private-login-name") == EMPTY
    assert bad["id"] in caplog.text and "string_pattern_mismatch" in caplog.text
    for private in ("private-login-name", "PRIVATE-ADDRESS", "PRIVATE-FREE-TEXT"):
        assert private not in caplog.text


def test_account_update_discards_invalid_preserved_about_me(mu_isolated_root, monkeypatch):
    from deeptutor.multi_user import identity

    record = save_user("student", "unused")
    record["about_me"] = {"address": "PRIVATE-ADDRESS ", "free_text": ""}
    monkeypatch.setattr(identity, "load_users", lambda: {"student": record})
    updated = save_user("student", "replacement-hash")
    assert "about_me" not in updated
    assert updated["hash"] == "replacement-hash"


def test_change_event_is_published_only_after_a_successful_save(mu_isolated_root, monkeypatch):
    from deeptutor.access import account

    user = save_user("root", "unused", role="admin")
    calls = []
    monkeypatch.setattr(
        account,
        "emit_account_event",
        lambda event, uid, at: calls.append((event, uid, at, get_about_me("root"))),
    )
    set_about_me("root", WRITTEN)
    assert len(calls) == 1
    event, uid, at, saved = calls[0]
    assert event == account.AccountEvent.about_me_changed
    assert uid == user["id"] and at and saved == WRITTEN
    with pytest.raises(ValidationError):
        set_about_me("root", {"address": " padded", "free_text": ""})
    set_about_me("missing", WRITTEN)
    assert len(calls) == 1


def test_compare_replace_saves_and_publishes_after_matching_value(mu_isolated_root, monkeypatch):
    from deeptutor.access import account

    user = save_user("student", "unused")
    events = []
    monkeypatch.setattr(
        account,
        "emit_account_event",
        lambda event, uid, at: events.append((event, uid, at, get_about_me("student"))),
    )

    assert replace_about_me_if_unchanged("student", EMPTY, WRITTEN) is AboutMeReplaceResult.SAVED
    assert get_about_me("student") == WRITTEN
    assert events == [(account.AccountEvent.about_me_changed, user["id"], events[0][2], WRITTEN)]
    assert events[0][2]


def test_compare_replace_does_not_write_or_publish_after_concurrent_edit(
    mu_isolated_root, monkeypatch
):
    from deeptutor.access import account

    save_user("student", "unused")
    set_about_me("student", WRITTEN)
    events = []
    monkeypatch.setattr(account, "emit_account_event", lambda *args: events.append(args))

    result = replace_about_me_if_unchanged("student", EMPTY, {"address": "小李", "free_text": ""})

    assert result is AboutMeReplaceResult.CHANGED
    assert get_about_me("student") == WRITTEN
    assert events == []


def test_compare_replace_reports_missing_account(mu_isolated_root):
    assert (
        replace_about_me_if_unchanged("missing", EMPTY, WRITTEN)
        is AboutMeReplaceResult.ACCOUNT_MISSING
    )


@pytest.mark.asyncio
async def test_self_service_http_round_trip_and_isolation(mu_isolated_root, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from deeptutor.api.routers import auth
    from deeptutor.services.auth import TokenPayload

    root = save_user("root", "unused", role="admin")
    student = save_user("student", "unused")
    save_user("other", "unused")
    tokens = {
        "root": TokenPayload(username="root", role="admin", user_id=root["id"]),
        "student": TokenPayload(username="student", role="user", user_id=student["id"]),
    }
    monkeypatch.setattr(auth, "decode_token", tokens.get)
    app = FastAPI()
    app.include_router(auth.router, prefix="/api/auth")
    url = "/api/auth/profile/about_me"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(url)).status_code == 401
        assert (await client.put(url, json=WRITTEN)).status_code == 401
        for token in tokens:
            headers = {"Authorization": f"Bearer {token}"}
            response = await client.get(url, headers=headers)
            assert response.status_code == 200 and response.json() == EMPTY
            response = await client.put(url, headers=headers, json=WRITTEN)
            assert response.status_code == 200 and response.json() == WRITTEN
            assert (await client.get(url, headers=headers)).json() == WRITTEN
            invalid = await client.put(
                url, headers=headers, json={"address": " padded", "free_text": ""}
            )
            assert invalid.status_code == 422
            assert (await client.get(url, headers=headers)).json() == WRITTEN
            assert (await client.put(url, headers=headers, json=EMPTY)).json() == EMPTY
        assert get_about_me("other") == EMPTY
        for retired in (
            "/api/auth/profile/learner-profile",
            "/api/auth/users/student/learner-profile",
            "/api/auth/users/student/about_me",
        ):
            assert (await client.get(retired, headers=headers)).status_code == 404
            assert (await client.put(retired, headers=headers, json=WRITTEN)).status_code == 404
