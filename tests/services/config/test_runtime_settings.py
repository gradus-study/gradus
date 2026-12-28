# Modified by the Gradus project, 2026.
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from deeptutor.services.config.model_catalog import SERVICE_NAMES
from deeptutor.services.config.runtime_settings import (
    SETTINGS_DERIVED_ENV_KEYS,
    RuntimeSettingsService,
    ensure_runtime_settings_files,
)

RUNTIME_ENV_KEYS = (
    "BACKEND_PORT",
    "FRONTEND_PORT",
    "NEXT_PUBLIC_API_BASE_EXTERNAL",
    "PUBLIC_API_BASE",
    "NEXT_PUBLIC_API_BASE",
    "CORS_ORIGIN",
    "CORS_ORIGINS",
    "DISABLE_SSL_VERIFY",
    "CHAT_ATTACHMENT_DIR",
    "AUTH_ENABLED",
    "NEXT_PUBLIC_AUTH_ENABLED",
    "AUTH_USERNAME",
    "AUTH_PASSWORD_HASH",
    "AUTH_TOKEN_EXPIRE_HOURS",
    "AUTH_COOKIE_SECURE",
)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _clear_runtime_env(monkeypatch) -> None:
    for key in RUNTIME_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def test_runtime_settings_creates_defaults_without_reading_dotenv(tmp_path: Path) -> None:
    legacy_env = tmp_path / ".env"
    legacy_env.write_text(
        "BACKEND_PORT=9001\nAUTH_ENABLED=true\n",
        encoding="utf-8",
    )
    service = RuntimeSettingsService(tmp_path / "settings")

    assert service.load_system(include_process_overrides=False)["backend_port"] == 8001
    assert "enabled" not in service.load_auth(include_process_overrides=False)
    assert (
        service.load_integrations(include_process_overrides=False)["turn_coordination"]["backend"]
        == "memory"
    )

    assert _read_json(service.path_for("system"))["backend_port"] == 8001
    assert "enabled" not in _read_json(service.path_for("auth"))


def test_legacy_question_key_in_runtime_json_loads_without_error(tmp_path: Path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    path = service.path_for("system")
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"backend_port": 8100, "deep_question": {"num_questions": 3}}),
        encoding="utf-8",
    )

    settings = service.load_system()

    assert settings["backend_port"] == 8100
    assert "deep_question" not in settings
    assert service.load_system() == settings


def test_unsupported_integrations_are_ignored_with_one_warning(tmp_path, caplog) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    path = service.path_for("integrations")
    path.parent.mkdir(parents=True)
    legacy = {"retired_backend_url": "https://private.example", "version": 2}
    path.write_text(json.dumps(legacy), encoding="utf-8")

    first = service.load_integrations()
    assert set(first) == {"version", "turn_coordination"}
    assert first["turn_coordination"]["backend"] == "memory"
    assert service.load_integrations() == first
    assert _read_json(path) == first
    service.save_integrations(legacy)
    warnings = [record for record in caplog.records if record.levelname == "WARNING"]
    assert len(warnings) == 1
    assert warnings[0].message == (
        "Unsupported integration settings ignored; local accounts and SQLite are used."
    )
    assert "private.example" not in caplog.text


def test_web_search_source_filter_defaults_to_safe_runtime_json(tmp_path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings")

    assert service.load_system()["web_search_source_filtering"] == {
        "enabled": True,
        "blocked_domains": [],
        "trusted_domains": [],
        "content_filtering": True,
        "use_educational_trusted_domains": False,
        "use_moderation": False,
    }

    service.save_system(
        {
            "web_search_source_filtering": {
                "enabled": True,
                "blocked_domains": ["unsafe.example"],
                "trusted_domains": [],
                "content_filtering": False,
                "use_educational_trusted_domains": True,
                "use_moderation": True,
            }
        }
    )
    assert service.load_system()["web_search_source_filtering"] == {
        "enabled": True,
        "blocked_domains": ["unsafe.example"],
        "trusted_domains": [],
        "content_filtering": False,
        "use_educational_trusted_domains": True,
        "use_moderation": True,
    }


def test_runtime_process_env_is_explicit_override(tmp_path: Path) -> None:
    service = RuntimeSettingsService(
        tmp_path / "settings",
        process_env={
            "DISABLE_SSL_VERIFY": "true",
            "BACKEND_PORT": "9100",
            "AUTH_ENABLED": "true",
        },
    )
    service.save_system({"backend_port": 8001, "frontend_port": 3782})
    service.save_auth({"enabled": False, "username": "admin"})
    service.save_integrations({"turn_coordination": {"backend": "memory"}})

    assert service.load_system()["backend_port"] == 9100
    assert service.load_system()["disable_ssl_verify"] is True
    assert "enabled" not in service.load_auth()
    assert _read_json(service.path_for("system"))["backend_port"] == 8001
    assert "enabled" not in _read_json(service.path_for("auth"))


def test_render_environment_uses_json_backed_runtime_names(monkeypatch, tmp_path: Path) -> None:
    _clear_runtime_env(monkeypatch)
    service = RuntimeSettingsService(tmp_path / "settings")
    service.save_system(
        {
            "backend_port": 8010,
            "frontend_port": 3790,
            "cors_origins": ["https://app.example"],
            "disable_ssl_verify": True,
        }
    )
    service.save_auth({"enabled": True, "username": "admin", "token_expire_hours": 12})

    env = service.render_environment()

    assert env["BACKEND_PORT"] == "8010"
    assert env["FRONTEND_PORT"] == "3790"
    assert env["CORS_ORIGINS"] == "https://app.example"
    assert env["DISABLE_SSL_VERIFY"] == "true"
    assert "AUTH_ENABLED" not in env
    assert "NEXT_PUBLIC_AUTH_ENABLED" not in env
    # Server-side proxy contract consumed by web/proxy.ts (the Next.js
    # middleware). Login is mandatory;
    # DEEPTUTOR_API_BASE_URL is where the frontend server reaches the backend
    # (falls back to the IPv4 loopback on <backend_port> when no in-network /
    # external base is configured — see the dedicated test below for why).
    assert "DEEPTUTOR_AUTH_ENABLED" not in env
    assert env["DEEPTUTOR_API_BASE_URL"] == "http://127.0.0.1:8010"
    assert env["AUTH_TOKEN_EXPIRE_HOURS"] == "12"
    assert "AUTH_SECRET" not in env


def test_api_base_url_falls_back_to_ipv4_loopback(monkeypatch, tmp_path: Path) -> None:
    """The server-side backend address must never be spelled "localhost".

    On a dual-stack host that name resolves to ::1 first, while uvicorn binds
    0.0.0.0 (IPv4 only) — so every /api/* rewrite issued by web/proxy.ts fails
    to connect. The launcher was fixed in #784; this is the Docker entrypoint
    path, which renders the same variable and must agree with it.
    """
    _clear_runtime_env(monkeypatch)
    service = RuntimeSettingsService(tmp_path / "settings")
    service.save_system({"backend_port": 8042})

    env = service.render_environment()

    assert env["DEEPTUTOR_API_BASE_URL"] == "http://127.0.0.1:8042"


def test_api_base_url_prefers_a_configured_base_over_the_loopback(
    monkeypatch, tmp_path: Path
) -> None:
    """The loopback is only a fallback: an explicit base still wins."""
    _clear_runtime_env(monkeypatch)
    service = RuntimeSettingsService(tmp_path / "settings")
    service.save_system(
        {
            "backend_port": 8042,
            "next_public_api_base": "http://backend.internal:9000",
        }
    )

    env = service.render_environment()

    assert env["DEEPTUTOR_API_BASE_URL"] == "http://backend.internal:9000"


def test_system_settings_accept_public_api_base_alias_and_normalize_origins(
    monkeypatch, tmp_path: Path
) -> None:
    _clear_runtime_env(monkeypatch)
    service = RuntimeSettingsService(tmp_path / "settings")

    system = service.save_system(
        {
            "public_api_base": "https://api.example.com/base",
            "cors_origins": "app.example.com; https://learn.example.com/path",
        }
    )

    assert system["next_public_api_base_external"] == "https://api.example.com/base"
    assert system["cors_origins"] == [
        "http://app.example.com",
        "https://learn.example.com",
    ]
    assert "public_api_base" not in _read_json(service.path_for("system"))


def test_exported_environment_does_not_become_runtime_override(monkeypatch, tmp_path: Path) -> None:
    _clear_runtime_env(monkeypatch)

    service = RuntimeSettingsService(tmp_path / "settings")
    service.save_system({"backend_port": 8010})
    service.save_auth({"enabled": False})

    service.export_environment(overwrite=True)
    assert service.load_system()["backend_port"] == 8010
    assert "enabled" not in service.load_auth()

    service.save_system({"backend_port": 8020})
    service.save_auth({"enabled": True})

    assert service.load_system()["backend_port"] == 8020
    assert "enabled" not in service.load_auth()


def test_existing_process_environment_remains_deployment_override(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BACKEND_PORT", "9100")
    service = RuntimeSettingsService(tmp_path / "settings")
    service.save_system({"backend_port": 8010})

    service.export_environment(overwrite=True)
    service.save_system({"backend_port": 8020})

    assert service.load_system()["backend_port"] == 9100


def test_startup_ensure_creates_missing_runtime_jsons_with_defaults(
    monkeypatch, tmp_path: Path, explicit_account
) -> None:
    _clear_runtime_env(monkeypatch)
    settings_dir = tmp_path / "settings"

    from deeptutor.services.config import model_catalog as model_catalog_module
    from deeptutor.services.config import runtime_settings as runtime_settings_module

    runtime_settings_module.RuntimeSettingsService._instances.clear()
    model_catalog_module.ModelCatalogService._instances.clear()
    monkeypatch.setattr(runtime_settings_module, "_global_settings_dir", lambda: settings_dir)
    monkeypatch.setattr(
        model_catalog_module.get_path_service(),
        "get_settings_file",
        lambda name: settings_dir / f"{name}.json",
    )

    ensure_runtime_settings_files()

    assert (settings_dir / "system.json").exists()
    assert (settings_dir / "auth.json").exists()
    assert (settings_dir / "integrations.json").exists()
    assert (settings_dir / "document_parsing.json").exists()
    assert (settings_dir / "model_catalog.json").exists()
    _parsing_file = _read_json(settings_dir / "document_parsing.json")
    assert _parsing_file["version"] == 2
    assert _parsing_file["engines"] == {"text_only": {}}
    assert _read_json(settings_dir / "system.json")["backend_port"] == 8001
    assert "enabled" not in _read_json(settings_dir / "auth.json")
    assert (
        _read_json(settings_dir / "integrations.json")["turn_coordination"]["backend"] == "memory"
    )
    assert set(_read_json(settings_dir / "model_catalog.json")["services"]) == set(SERVICE_NAMES)


RETIRED_ENGINES = [
    "mineru",
    "ovisocr",
    "paddlevl",
    "docling",
    "liteparse",
    "markitdown",
    "tika",
    "pymupdf4llm",
]


@pytest.mark.parametrize(
    "engine",
    RETIRED_ENGINES,
)
def test_retired_document_parsing_engine_maps_to_default_with_warning(
    tmp_path: Path, engine: str
) -> None:
    from deeptutor.services.config.runtime_settings import DEFAULT_DOCUMENT_PARSING_SETTINGS

    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    service.path_for("document_parsing").parent.mkdir(parents=True, exist_ok=True)
    service.path_for("document_parsing").write_text(
        json.dumps(
            {
                "version": 2,
                "engine": engine,
                "engines": {
                    "pymupdf4llm": {
                        "write_images": True,
                        "image_format": "webp",
                        "image_dpi": 300,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    loaded = service.load_document_parsing(include_process_overrides=False)

    assert loaded["engine"] == DEFAULT_DOCUMENT_PARSING_SETTINGS["engine"] == "text_only"
    assert loaded["engines"] == {"text_only": {}}


def test_each_retired_engine_warns_once_per_process(tmp_path: Path) -> None:
    code = """
import json, logging, sys
from pathlib import Path
from deeptutor.services.config.runtime_settings import RuntimeSettingsService

warnings = []


class Capture(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            warnings.append(record.getMessage())


logging.getLogger("deeptutor.services.config.runtime_settings").addHandler(Capture())
service = RuntimeSettingsService(Path(sys.argv[1]), process_env={})
path = service.path_for("document_parsing")
path.parent.mkdir(parents=True, exist_ok=True)
seen = {}
for engine in json.loads(sys.argv[2]):
    warnings.clear()
    for _ in range(2):
        # Loading may write the replacement back, so the old choice is stored again.
        path.write_text(json.dumps({"version": 2, "engine": engine, "engines": {}}))
        service.load_document_parsing(include_process_overrides=False)
    seen[engine] = list(warnings)
print(json.dumps(seen))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "settings"), json.dumps(RETIRED_ENGINES)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout.splitlines()[-1])
    assert list(seen) == RETIRED_ENGINES
    for engine, warnings in seen.items():
        assert len(warnings) == 1, engine
        assert "is unavailable" in warnings[0]


def test_document_parsing_legacy_filename_rename(tmp_path: Path) -> None:
    """A pre-existing v2 ``mineru.json`` is renamed to ``document_parsing.json``
    on first load, preserving its contents."""
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    existing = service.save_document_parsing({"engine": "text_only"})
    # save_document_parsing already writes the new filename; simulate an old
    # install by moving it back to the legacy name.
    service.path_for("document_parsing").rename(service.path_for("mineru"))
    assert service.path_for("mineru").exists()
    assert not service.path_for("document_parsing").exists()

    full = service.load_document_parsing(include_process_overrides=False)
    assert full["engine"] == "text_only"
    assert full["engines"] == existing["engines"]
    # File was renamed in place, not duplicated.
    assert service.path_for("document_parsing").exists()
    assert not service.path_for("mineru").exists()


@pytest.mark.parametrize(
    "selection",
    [None, {"profile_id": "pictures", "model_id": "vision"}, {"profile_id": "old"}, "old"],
)
def test_document_parsing_load_ignores_retired_model_selection(tmp_path: Path, selection) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    saved = service.save_document_parsing({"engine": "text_only"})
    path = service.path_for("document_parsing")
    path.write_text(json.dumps({**saved, "image_description_model": selection}), encoding="utf-8")

    assert service.load_document_parsing(include_process_overrides=False) == saved
    assert json.loads(path.read_text(encoding="utf-8")) == saved
    assert service.load_document_parsing(include_process_overrides=False) == saved


def test_document_parsing_load_drops_retired_image_caption_setting(tmp_path: Path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    saved = service.save_document_parsing({"engine": "text_only"})
    path = service.path_for("document_parsing")
    path.write_text(json.dumps({**saved, "image_caption": True}), encoding="utf-8")

    assert service.load_document_parsing(include_process_overrides=False) == saved
    assert json.loads(path.read_text(encoding="utf-8")) == saved


def test_document_parsing_fresh_default_engine_is_text_only(tmp_path: Path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    full = service.load_document_parsing(include_process_overrides=False)
    assert full["engine"] == "text_only"
    assert full["engines"]["text_only"] == {}


def test_runtime_settings_can_ignore_process_overrides(tmp_path: Path) -> None:
    service = RuntimeSettingsService(
        tmp_path / "settings",
        process_env={
            "DEEPTUTOR_IGNORE_PROCESS_ENV_OVERRIDES": "1",
            "BACKEND_PORT": "9901",
            "AUTH_ENABLED": "true",
        },
    )
    service.save_system({"backend_port": 8001})
    service.save_auth({"enabled": False})

    assert service.load_system()["backend_port"] == 8001
    assert "enabled" not in service.load_auth()


def test_a_saved_setting_takes_effect_while_the_launcher_managed_backend_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saving a setting must change what the live backend reports.

    The deployment settings exporter renders system.json into the backend child's
    environment. Taken for an override by the operator, such a value would outrank
    the file forever: saving would write the file while the live API kept answering
    with the startup value.
    """
    # The deployment settings exporter exports with ``overwrite=True`` into its own process
    # environment; the dict keeps this test's export out of the real one.
    monkeypatch.setattr(os, "environ", {})
    launcher = RuntimeSettingsService(tmp_path / "settings", process_env={})
    launcher.save_system({"disable_ssl_verify": True, "backend_port": 8001})
    rendered = launcher.export_environment(overwrite=True)

    # What the launcher hands its children: the rendered settings, plus the port
    # it resolved after a conflict, plus the list of keys that really did come
    # out of the files.
    child_env = {**rendered, "BACKEND_PORT": "8100"}
    child_env[SETTINGS_DERIVED_ENV_KEYS] = ",".join(
        sorted(
            key
            for key in launcher.settings_derived_keys()
            if child_env.get(key) == rendered.get(key)
        )
    )
    backend = RuntimeSettingsService(tmp_path / "settings", process_env=child_env)

    assert backend.load_system()["disable_ssl_verify"] is True
    backend.save_system({**backend.load_system(), "disable_ssl_verify": False})
    assert backend.load_system()["disable_ssl_verify"] is False
    assert _read_json(backend.path_for("system"))["disable_ssl_verify"] is False
    backend.save_system({**backend.load_system(), "disable_ssl_verify": True})
    assert backend.load_system()["disable_ssl_verify"] is True

    # The port the launcher resolved is not a settings-derived value, so the
    # environment still outranks the file for it.
    assert backend.load_system()["backend_port"] == 8100


def test_operator_env_still_outranks_the_file_in_a_launcher_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A variable the operator set is passed through, not relabelled (#1536)."""
    operator_env = {"DISABLE_SSL_VERIFY": "false"}
    monkeypatch.setattr(os, "environ", dict(operator_env))
    launcher = RuntimeSettingsService(tmp_path / "settings", process_env=operator_env)
    launcher.save_system({"disable_ssl_verify": True})

    launcher.export_environment(overwrite=True)
    assert "DISABLE_SSL_VERIFY" not in launcher.settings_derived_keys()

    backend = RuntimeSettingsService(
        tmp_path / "settings",
        process_env={
            **operator_env,
            SETTINGS_DERIVED_ENV_KEYS: ",".join(sorted(launcher.settings_derived_keys())),
        },
    )
    assert backend.load_system()["disable_ssl_verify"] is False


def test_auth_private_login_hosts_process_env_override(tmp_path: Path) -> None:
    service = RuntimeSettingsService(
        tmp_path / "settings",
        process_env={"AUTH_PRIVATE_LOGIN_HOSTS": "Private.Example;tailnet.example:8443"},
    )
    service.save_auth({"private_login_hosts": ["unused.example"]})

    assert service.load_auth()["private_login_hosts"] == [
        "private.example",
        "tailnet.example:8443",
    ]
    assert _read_json(service.path_for("auth"))["private_login_hosts"] == ["unused.example"]


def test_chat_attachment_limits_defaults_and_clamping(tmp_path: Path) -> None:
    service = RuntimeSettingsService(tmp_path / "settings", process_env={})
    system = service.load_system()
    assert system["chat_attachment_max_file_mb"] == 80
    assert system["chat_attachment_max_total_mb"] == 100
    assert system["chat_attachment_max_chars_per_doc"] == 200_000
    assert system["chat_attachment_max_chars_total"] == 150_000

    # Total below the per-file cap is contradictory — lifted to match.
    saved = service.save_system(
        {"chat_attachment_max_file_mb": 200, "chat_attachment_max_total_mb": 50}
    )
    assert saved["chat_attachment_max_file_mb"] == 200
    assert saved["chat_attachment_max_total_mb"] == 200

    # Out-of-range / garbage values clamp or fall back to defaults.
    saved = service.save_system(
        {
            "chat_attachment_max_file_mb": 10_000,
            "chat_attachment_max_total_mb": 0,
            "chat_attachment_max_chars_per_doc": "not-a-number",
            "chat_attachment_max_chars_total": 1,
        }
    )
    assert saved["chat_attachment_max_file_mb"] == 1024
    assert saved["chat_attachment_max_total_mb"] == 1024
    assert saved["chat_attachment_max_chars_per_doc"] == 200_000
    assert saved["chat_attachment_max_chars_total"] == 10_000


def test_chat_attachment_limits_env_overrides(tmp_path: Path) -> None:
    service = RuntimeSettingsService(
        tmp_path / "settings",
        process_env={
            "CHAT_ATTACHMENT_MAX_FILE_MB": "64",
            "CHAT_ATTACHMENT_MAX_TOTAL_MB": "128",
            "CHAT_ATTACHMENT_MAX_CHARS_PER_DOC": "400000",
            "CHAT_ATTACHMENT_MAX_CHARS_TOTAL": "300000",
        },
    )
    service.save_system({})

    effective = service.load_system()
    assert effective["chat_attachment_max_file_mb"] == 64
    assert effective["chat_attachment_max_total_mb"] == 128
    assert effective["chat_attachment_max_chars_per_doc"] == 400_000
    assert effective["chat_attachment_max_chars_total"] == 300_000
    # The file keeps the stored (default) values — env is a process override.
    assert _read_json(service.path_for("system"))["chat_attachment_max_file_mb"] == 80
