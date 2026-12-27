# Modified by the Gradus project, 2026.
"""What a student chooses for language, theme and page layout, and what of it is saved."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from deeptutor.services.settings import interface_settings

pytestmark = pytest.mark.no_account


def _saved(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("theme", ["snow", "dark"])
def test_file_with_one_language_uses_it_for_answers_too(student, interface_file, as_user, theme):
    """The settings page and the service that prepares answers read an old file the same way."""
    interface_file.write_text(json.dumps({"theme": theme, "language": "zh"}), encoding="utf-8")

    page = student.get("/api/settings").json()["ui"]
    with as_user("alice"):
        answers = interface_settings.get_ui_settings()

    for settings in (page, answers):
        assert settings["theme"] == theme
        assert settings["language"] == "zh"
        assert settings["response_language"] == "zh"


@pytest.mark.parametrize(
    ("saved", "language", "response_language", "configured"),
    [
        ({"theme": "dark"}, "zh", "zh", False),
        ({"theme": "dark", "language": "en", "response_language": "ja"}, "en", "ja", True),
        ({"theme": "dark", "language": "en"}, "en", "en", True),
    ],
    ids=["nothing-chosen", "both-chosen", "one-chosen"],
)
def test_browser_language_applies_only_until_the_account_chooses(
    student, interface_file, saved, language, response_language, configured
):
    interface_file.write_text(json.dumps(saved), encoding="utf-8")

    response = student.get("/api/settings/ui", headers={"Accept-Language": "zh-TW"})

    assert response.json() == {
        "theme": "dark",
        "language": language,
        "response_language": response_language,
        "authenticated": True,
        "language_configured": configured,
    }


@pytest.mark.parametrize(
    ("language", "response_language"), [("en", "en"), ("zh", "en"), ("ja", "en"), ("en", "zh")]
)
def test_interface_and_answer_language_are_saved_separately(
    student, interface_file, language, response_language
):
    choice = {"theme": "snow", "language": language, "response_language": response_language}

    response = student.put("/api/settings/ui", json=choice)

    assert response.status_code == 200
    assert _saved(interface_file) == choice
    for settings in (
        response.json(),
        student.get("/api/settings").json()["ui"],
        student.get("/api/settings/ui").json(),
    ):
        assert settings["language"] == language
        assert settings["response_language"] == response_language


@pytest.mark.parametrize("language", ["en", "zh", "ja"])
def test_language_switch_keeps_the_answer_language(student, interface_file, language):
    interface_file.write_text('{"language": "en", "response_language": "ja"}', encoding="utf-8")

    response = student.put("/api/settings/language", json={"language": language})

    assert response.json() == {"language": language}
    assert _saved(interface_file) == {"language": language, "response_language": "ja"}


@pytest.mark.parametrize(
    ("route", "field"),
    [("ui", "language"), ("ui", "response_language"), ("language", "language")],
)
def test_unsupported_language_is_refused_and_not_saved(student, interface_file, route, field):
    interface_file.write_text('{"language": "zh"}', encoding="utf-8")

    response = student.put(f"/api/settings/{route}", json={field: "xx"})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    assert _saved(interface_file) == {"language": "zh"}


@pytest.mark.parametrize("response_language", ["ja", "pt", "ms", "vi"])
def test_answers_can_use_more_languages_than_the_interface(
    student, interface_file, response_language
):
    student.put("/api/settings/ui", json={"language": "en"})

    response = student.put("/api/settings/ui", json={"response_language": response_language})

    assert response.json()["response_language"] == response_language
    assert _saved(interface_file) == {"language": "en", "response_language": response_language}
    reread = student.get("/api/settings").json()["ui"]
    assert reread["response_language"] == response_language


def test_changing_one_language_never_changes_the_other(student, interface_file):
    student.put("/api/settings/ui", json={"language": "en", "response_language": "ja"})

    for change, expected in [
        ({"language": "zh"}, ("zh", "ja")),
        ({"response_language": "zh"}, ("zh", "zh")),
        ({"language": "en"}, ("en", "zh")),
    ]:
        response = student.put("/api/settings/ui", json=change).json()
        assert (response["language"], response["response_language"]) == expected
        saved = _saved(interface_file)
        assert (saved["language"], saved["response_language"]) == expected


def test_code_block_theme_leaves_page_theme_and_language_alone(student, interface_file):
    interface_file.write_text('{"theme": "dark", "language": "zh"}', encoding="utf-8")

    response = student.put("/api/settings/ui", json={"code_block_theme": "dracula"}).json()

    assert (response["theme"], response["language"]) == ("dark", "zh")
    assert response["code_block_theme"] == "dracula"
    assert _saved(interface_file) == {
        "theme": "dark",
        "language": "zh",
        "code_block_theme": "dracula",
    }


def test_saved_theme_and_language_are_returned(student, interface_file):
    interface_file.write_text('{"theme": "dark", "language": "zh"}', encoding="utf-8")

    response = student.get("/api/settings/ui").json()

    assert response["theme"] == "dark"
    assert response["language"] == "zh"


def test_choosing_values_that_equal_the_defaults_still_saves_them(student, interface_file):
    interface_file.write_text('{"theme": "dark", "language": "zh"}', encoding="utf-8")

    student.put("/api/settings/ui", json={"theme": "snow", "language": "en"})

    assert _saved(interface_file) == {"theme": "snow", "language": "en"}
    reread = student.get("/api/settings").json()["ui"]
    assert (reread["theme"], reread["language"]) == ("snow", "en")


def test_following_the_system_theme_is_a_saved_choice(student, interface_file):
    interface_file.write_text('{"theme": "dark"}', encoding="utf-8")

    student.put("/api/settings/ui", json={"theme": "system", "language": "en"})
    assert _saved(interface_file) == {"theme": "system", "language": "en"}
    assert student.get("/api/settings").json()["ui"]["theme"] == "system"

    assert student.put("/api/settings/theme", json={"theme": "glass"}).json() == {"theme": "glass"}
    assert _saved(interface_file)["theme"] == "glass"
    student.put("/api/settings/theme", json={"theme": "system"})
    assert _saved(interface_file)["theme"] == "system"


def test_one_change_does_not_save_todays_defaults(student, interface_file):
    """Otherwise the account would stop following every default that changes later."""
    student.put("/api/settings/theme", json={"theme": "dark"})

    assert _saved(interface_file) == {"theme": "dark"}
    assert student.get("/api/settings").json()["ui"]["language"] == "en"


def test_reading_formulas_aloud_can_be_switched_off(student, interface_file):
    response = student.put("/api/settings/voice-math-speak", json={"voice_math_speak": False})

    assert response.json() == {"voice_math_speak": False}
    assert _saved(interface_file) == {"voice_math_speak": False}
    reread = student.get("/api/settings").json()["ui"]
    assert reread["voice_math_speak"] is False
    assert reread["voice_autoplay"] is False


def test_page_layout_from_an_older_version_loses_only_its_starters(student, interface_file):
    chat = {
        "hidden_modes": ["deep_research"],
        "controls": {"voice": False},
        "starters": {"explain": [{"label": "Old title", "prompt": "Old prompt"}]},
    }
    interface_file.write_text(
        json.dumps({"theme": "dark", "page_customization": {"chat": chat}}), encoding="utf-8"
    )

    layout = student.get("/api/settings/page-customization").json()["chat"]

    assert layout["hidden_modes"] == ["deep_research"]
    assert layout["controls"]["voice"] is False
    assert "starters" not in layout


def test_no_change_is_lost_when_pages_and_tutor_save_at_once(
    site, sign_in, interface_file, as_user
):
    """Pages save through the routes, the setup tool of the tutor through the settings service."""
    lost: list[str] = []
    pages = {
        "voice-autoplay": ("voice_autoplay", [True, False]),
        "voice-math-speak": ("voice_math_speak", [False, True]),
        "chat-response-timeout": ("chat_response_timeout", [60, 90]),
        "theme": ("theme", ["dark", "light"]),
    }
    browsers = {route: sign_in("alice") for route in pages}
    start = threading.Barrier(len(pages) + 4)

    def page(route: str) -> None:
        field, values = pages[route]
        start.wait()
        for value in values * 4:
            browsers[route].put(f"/api/settings/{route}", json={field: value})
            if _saved(interface_file).get(field) != value:
                lost.append(field)

    def tutor(field: str) -> None:
        with as_user("alice"):
            start.wait()
            for value in range(20):
                interface_settings.set_ui_setting(field, value)
                if _saved(interface_file).get(field) != value:
                    lost.append(field)

    with ThreadPoolExecutor(len(pages) + 4) as pool:
        writers = [pool.submit(page, route) for route in pages]
        writers += [pool.submit(tutor, f"tutor_{index}") for index in range(4)]
    for writer in writers:
        writer.result()

    assert lost == []
    assert _saved(interface_file) == {
        "voice_autoplay": False,
        "voice_math_speak": True,
        "chat_response_timeout": 90,
        "theme": "light",
        **{f"tutor_{index}": 19 for index in range(4)},
    }


@pytest.mark.parametrize(("seconds", "status"), [(29, 422), (30, 200), (1800, 200), (1801, 422)])
def test_waiting_time_for_answers_has_limits(student, interface_file, seconds, status):
    """Too short cuts off slow tools; too long leaves a dead connection open."""
    interface_file.write_text('{"chat_response_timeout": 60}', encoding="utf-8")

    response = student.put(
        "/api/settings/chat-response-timeout", json={"chat_response_timeout": seconds}
    )

    assert response.status_code == status
    kept = seconds if status == 200 else 60
    assert _saved(interface_file)["chat_response_timeout"] == kept


def test_full_disk_while_saving_keeps_the_previous_file(student, interface_file, monkeypatch):
    interface_file.write_text('{"theme": "dark", "language": "zh"}', encoding="utf-8")

    def disk_full(_descriptor: int) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr("os.fsync", disk_full)
        with pytest.raises(OSError, match="No space left on device"):
            student.put("/api/settings/theme", json={"theme": "light"})

    assert interface_file.read_text(encoding="utf-8") == '{"theme": "dark", "language": "zh"}'
    assert [path.name for path in interface_file.parent.iterdir()] == ["interface.json"]
    student.put("/api/settings/theme", json={"theme": "light"})
    assert _saved(interface_file) == {"theme": "light", "language": "zh"}
