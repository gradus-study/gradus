"""Release migration on synthetic deployment trees, without loading real settings."""

import fcntl
import json
from pathlib import Path
import stat

import pytest

from deeptutor.services.config.model_catalog import ModelCatalogService
from deeptutor.services.config.provider_links import resolve_profile_provider
from deeptutor.services.path_service import PathService
from scripts.migrate.settings_catalog_and_tools import main


def _write(root: Path, name: str, payload: dict) -> Path:
    path = PathService(workspace_root=root).get_settings_file(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    path.chmod(0o640)
    return path


def test_dry_run_apply_and_repeat_preserve_backups_and_other_settings(tmp_path, capsys):
    catalog = _write(
        tmp_path,
        "model_catalog",
        {
            "version": 1,
            "services": {"imagegen": {}, "videogen": {}, "llm": {"profiles": []}},
        },
    )
    interfaces = [
        _write(
            root,
            "interface",
            {
                "theme": "dark",
                "enabled_optional_tools": ["reason", "retired_tool", "imagegen", 7],
            },
        )
        for root in (tmp_path, tmp_path / "users/alice", tmp_path / "users/bob")
    ]
    originals = {path: path.read_bytes() for path in (catalog, *interfaces)}
    before_files = sorted(tmp_path.rglob("*"))
    args = ["--data-root", str(tmp_path)]

    assert main(args) == 0
    assert "4 files would change" in capsys.readouterr().out
    assert main([*args, "--dry-run"]) == 0
    assert sorted(tmp_path.rglob("*")) == before_files
    assert {path: path.read_bytes() for path in originals} == originals

    assert main([*args, "--apply"]) == 0
    assert "4 files changed" in capsys.readouterr().out
    for path, original in originals.items():
        backup = path.with_name(f"{path.name}.before-settings-migration.bak")
        assert backup.read_bytes() == original
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert json.loads(catalog.read_text())["services"] == {"llm": {"profiles": []}}
    for path in interfaces:
        assert json.loads(path.read_text()) == {
            "theme": "dark",
            "enabled_optional_tools": ["reason"],
        }
    migrated = {path: path.read_bytes() for path in originals}
    assert main([*args, "--apply"]) == 0
    assert capsys.readouterr().out == "0 files changed\n"
    assert {path: path.read_bytes() for path in originals} == migrated
    assert set(ModelCatalogService(path=catalog).load()["services"]) == {
        "llm",
        "task",
        "embedding",
        "search",
        "tts",
        "stt",
    }


def test_made_up_services_are_preserved_for_operator_review(tmp_path):
    path = _write(tmp_path, "model_catalog", {"services": {"imagegen": {}, "made_up": {}}})
    assert main(["--data-root", str(tmp_path), "--apply"]) == 0
    assert json.loads(path.read_text()) == {"services": {"made_up": {}}}
    with pytest.raises(ValueError, match="made_up"):
        ModelCatalogService(path=path).load()


def test_apply_migrates_admin_and_each_personal_catalog(tmp_path, capsys):
    roots = (tmp_path, tmp_path / "users/alice", tmp_path / "users/bob")
    catalogs = [
        _write(
            root,
            "model_catalog",
            {
                "version": 1,
                "services": {
                    "imagegen": {},
                    "videogen": {},
                    "llm": {"profiles": []},
                },
            },
        )
        for root in roots
    ]
    originals = {path: path.read_bytes() for path in catalogs}
    args = ["--data-root", str(tmp_path)]

    assert main(args) == 0
    assert "3 files would change" in capsys.readouterr().out
    assert all(path.read_bytes() == original for path, original in originals.items())

    assert main([*args, "--apply"]) == 0
    assert "3 files changed" in capsys.readouterr().out
    for path, original in originals.items():
        backup = path.with_name(f"{path.name}.before-settings-migration.bak")
        assert backup.read_bytes() == original
        catalog = ModelCatalogService(path=path).read_metadata()
        assert set(catalog["services"]) == {"llm"}


def test_apply_preserves_openai_auto_and_converts_anthropic(tmp_path):
    path = _write(
        tmp_path,
        "model_catalog",
        {
            "services": {
                "llm": {
                    "profiles": [
                        {
                            "id": "openai-profile",
                            "binding": "openai",
                            "wire_api": "auto",
                            "models": [{"id": "m", "model": "fixture"}],
                        },
                        {
                            "id": "anthropic-profile",
                            "binding": "anthropic",
                            "models": [{"id": "a", "model": "fixture"}],
                        },
                    ]
                }
            }
        },
    )
    assert main(["--data-root", str(tmp_path), "--apply"]) == 0
    loaded = ModelCatalogService(path=path).load()["services"]["llm"]["profiles"]
    openai, anthropic = loaded
    assert (openai["binding"], openai["base_url"], openai["wire_api"]) == (
        "custom",
        "https://api.openai.com/v1",
        "auto",
    )
    assert anthropic["binding"] == "custom"
    assert anthropic["api_format"] == "anthropic"
    assert anthropic["base_url"] == "https://api.anthropic.com/v1"
    resolved = resolve_profile_provider(
        {"services": {"llm": {"profiles": [openai]}}}, "llm", openai
    )
    assert (resolved["base_url"], resolved["api_format"]) == (
        "https://api.openai.com/v1",
        "auto",
    )


def test_apply_converts_model_and_connection_override_bindings(tmp_path):
    path = _write(
        tmp_path,
        "model_catalog",
        {
            "connections": [
                {
                    "id": "conn",
                    "source_service": "llm",
                    "service_overrides": {"embedding": {"enabled": True, "binding": "openai"}},
                }
            ],
            "services": {
                "llm": {
                    "profiles": [
                        {
                            "id": "profile",
                            "binding": "custom",
                            "base_url": "https://gateway.example/v1",
                            "models": [{"id": "model", "model": "fixture", "binding": "mistral"}],
                        }
                    ]
                },
                "embedding": {"profiles": [{"id": "embed", "connection_id": "conn"}]},
            },
        },
    )
    assert main(["--data-root", str(tmp_path), "--apply"]) == 0
    catalog = ModelCatalogService(path=path).load()
    profile = catalog["services"]["llm"]["profiles"][0]
    assert profile["models"][0]["binding"] == "custom"
    assert "base_url" not in profile["models"][0]
    assert resolve_profile_provider(catalog, "llm", profile, profile["models"][0])["base_url"] == (
        "https://gateway.example/v1"
    )
    override = catalog["connections"][0]["service_overrides"]["embedding"]
    assert (override["binding"], override["base_url"]) == (
        "custom",
        "https://api.openai.com/v1/embeddings",
    )


def test_override_binding_keeps_the_stored_connection_endpoint(tmp_path):
    path = _write(
        tmp_path,
        "model_catalog",
        {
            "connections": [
                {
                    "id": "conn",
                    "base_url": "https://gateway.example/v1",
                    "service_overrides": {"llm": {"enabled": True, "binding": "openai"}},
                }
            ],
            "services": {"llm": {"profiles": [{"id": "linked", "connection_id": "conn"}]}},
        },
    )
    assert main(["--data-root", str(tmp_path), "--apply"]) == 0
    catalog = ModelCatalogService(path=path).load()
    override = catalog["connections"][0]["service_overrides"]["llm"]
    assert override["binding"] == "custom"
    assert "base_url" not in override
    assert catalog["services"]["llm"]["profiles"][0]["base_url"] == "https://gateway.example/v1"


def test_model_binding_without_a_profile_endpoint_is_refused(tmp_path, capsys):
    path = _write(
        tmp_path,
        "model_catalog",
        {
            "services": {
                "llm": {
                    "profiles": [
                        {
                            "id": "bare",
                            "binding": "custom",
                            "models": [{"id": "m", "model": "fixture", "binding": "mistral"}],
                        }
                    ]
                }
            }
        },
    )
    original = path.read_bytes()
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    error = capsys.readouterr().err
    assert str(path) in error and "'bare'" in error and "'m'" in error
    assert path.read_bytes() == original


@pytest.mark.parametrize(("service", "binding"), [("llm", "azure_openai"), ("embedding", "ollama")])
def test_unsupported_bindings_abort_all_writes_with_location(tmp_path, capsys, service, binding):
    path = _write(
        tmp_path,
        "model_catalog",
        {
            "services": {
                "llm": {"profiles": [{"id": "keep-me", "binding": "openai"}]},
                "embedding": {"profiles": []},
            }
        },
    )
    payload = json.loads(path.read_text())
    payload["services"][service]["profiles"].append({"id": "reject-me", "binding": binding})
    path.write_text(json.dumps(payload))
    original = path.read_bytes()
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    error = capsys.readouterr().err
    assert str(path) in error and "reject-me" in error
    assert path.read_bytes() == original
    assert not list(tmp_path.rglob("*.bak"))


def test_vendor_without_a_default_endpoint_is_refused_when_none_is_stored(tmp_path, capsys):
    # vllm had no default endpoint, so custom would have nothing to call.
    path = _write(
        tmp_path,
        "model_catalog",
        {"services": {"llm": {"profiles": [{"id": "local", "binding": "vllm", "models": []}]}}},
    )
    original = path.read_bytes()
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    error = capsys.readouterr().err
    assert str(path) in error and "'local'" in error and "no endpoint" in error
    assert path.read_bytes() == original


def test_unknown_profile_binding_fails_with_file_and_profile_id(tmp_path, capsys):
    path = _write(
        tmp_path,
        "model_catalog",
        {"services": {"llm": {"profiles": [{"id": "needs-review", "binding": "mystery"}]}}},
    )
    original = path.read_bytes()
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    error = capsys.readouterr().err
    assert str(path) in error
    assert "needs-review" in error
    assert path.read_bytes() == original
    assert not list(tmp_path.rglob("*.bak"))


@pytest.mark.parametrize("value", [None, "reason", {"reason": True}])
def test_non_list_tool_selections_abort_before_any_writes(tmp_path, capsys, value):
    catalog = _write(tmp_path, "model_catalog", {"services": {"imagegen": {}}})
    interface = _write(tmp_path / "users/alice", "interface", {"enabled_optional_tools": value})
    originals = {path: path.read_bytes() for path in (catalog, interface)}
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    assert "enabled_optional_tools must be a list" in capsys.readouterr().err
    assert {path: path.read_bytes() for path in originals} == originals
    assert not list(tmp_path.rglob("*.bak"))


def test_missing_preferences_remain_unset(tmp_path, capsys):
    path = _write(tmp_path, "interface", {"language": "ja"})
    original = path.read_bytes()
    assert main(["--data-root", str(tmp_path), "--apply"]) == 0
    assert capsys.readouterr().out == "0 files changed\n"
    assert path.read_bytes() == original
    assert not list(tmp_path.rglob("*.bak"))


def test_locked_settings_abort_without_backups(tmp_path, capsys):
    path = _write(tmp_path, "interface", {"enabled_optional_tools": ["retired_tool"]})
    with path.open("rb") as locked:
        fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    assert "error:" in capsys.readouterr().err
    assert json.loads(path.read_text())["enabled_optional_tools"] == ["retired_tool"]
    assert not list(tmp_path.rglob("*.bak"))


def test_conflicting_backup_prevents_overwrite(tmp_path, capsys):
    path = _write(tmp_path, "interface", {"enabled_optional_tools": ["retired_tool"]})
    original = path.read_bytes()
    backup = path.with_name(f"{path.name}.before-settings-migration.bak")
    backup.write_bytes(b"preserve this earlier backup")
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    assert "existing backup differs" in capsys.readouterr().err
    assert path.read_bytes() == original
    assert backup.read_bytes() == b"preserve this earlier backup"


def test_symlinked_settings_are_refused(tmp_path, capsys):
    path = _write(tmp_path, "interface", {"enabled_optional_tools": ["retired_tool"]})
    target = path.with_suffix(".original")
    path.rename(target)
    path.symlink_to(target)
    assert main(["--data-root", str(tmp_path), "--apply"]) == 1
    assert "symbolic link" in capsys.readouterr().err
    assert path.is_symlink()
    assert not list(tmp_path.rglob("*.bak"))


def test_document_parsing_files_are_printed_backed_up_and_deleted(tmp_path, capsys):
    settings = PathService(workspace_root=tmp_path).get_settings_dir()
    settings.mkdir(parents=True)
    current = settings / "document_parsing.json"
    legacy = settings / "mineru.json"
    current.write_text(
        json.dumps(
            {
                "engine": "text_only",
                "auto_ocr_fallback": True,
                "visual_assets_referenced_blocks_only": False,
                "engines": {"text_only": {"api_token": "not printed"}},
            }
        ),
        encoding="utf-8",
    )
    legacy.write_text(
        json.dumps({"engine": "mineru", "auto_ocr_fallback": False}), encoding="utf-8"
    )
    originals = {path: path.read_bytes() for path in (current, legacy)}
    args = ["--data-root", str(tmp_path)]

    assert main(args) == 0
    output = capsys.readouterr().out
    assert '"auto_ocr_fallback": true' in output
    assert '"visual_assets_referenced_blocks_only": false' in output
    assert "not printed" not in output
    assert current.exists() and legacy.exists()
    assert main([*args, "--apply"]) == 0
    assert not current.exists() and not legacy.exists()
    for path, original in originals.items():
        assert path.with_name(f"{path.name}.before-settings-migration.bak").read_bytes() == original

    capsys.readouterr()
    assert main([*args, "--apply"]) == 0
    assert capsys.readouterr().out == "0 files changed\n"


def test_a_personal_document_parsing_file_is_backed_up_and_deleted(tmp_path):
    account = tmp_path / "users" / "student-1"
    settings = PathService(workspace_root=account).get_settings_dir()
    settings.mkdir(parents=True)
    personal = settings / "document_parsing.json"
    personal.write_text(json.dumps({"engine": "text_only"}), encoding="utf-8")
    original = personal.read_bytes()

    assert main(["--data-root", str(tmp_path), "--apply"]) == 0

    assert not personal.exists()
    backup = personal.with_name("document_parsing.json.before-settings-migration.bak")
    assert backup.read_bytes() == original
