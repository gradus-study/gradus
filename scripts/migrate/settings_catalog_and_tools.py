"""Remove retired model services, optional tools, and document parser settings.

Delete when: staging and production have migrated and the rollback period is over.
Run on staging and production at the next release before this code ships.
Stop the application first; advisory locks exclude concurrent migration runs.
Pass the deployment data directory with --data-root. Dry-run is the default;
--apply saves byte-for-byte .before-settings-migration.bak backups before writes.
Only imagegen/videogen services are removed; other unknown services need review.
Malformed tool selections are refused rather than replaced with new defaults.
Retired vendor bindings become custom, keeping the stored format and endpoint and
filling in the vendor's old default endpoint when a profile or connection had none;
Azure and non-OpenAI-compatible embeddings are refused for operator review.
document_parsing.json and mineru.json are deleted; dry-run prints the stored
engine and feature-toggle values so the operator can review them before removal.
Run from the repository root: python -m scripts.migrate.settings_catalog_and_tools
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from typing import Any

from deeptutor.services.path_service import PathService
from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

_LLM_DEFAULTS = {
    "custom": "",
    "custom_anthropic": "",
    "azure_openai": "",
    "openrouter": "https://openrouter.ai/api/v1",
    "edenai": "https://api.edenai.run/v3",
    "aihubmix": "https://aihubmix.com/v1",
    "siliconflow": "https://api.siliconflow.cn/v1",
    "novita": "https://api.novita.ai/openai",
    "atlascloud": "https://api.atlascloud.ai/v1",
    "unifically": "https://api.unifically.com/v1",
    "cheaperinference": "https://api.cheaperinference.com/v1",
    "api_route": "https://global.api-route.com/v1",
    "requesty": "https://router.requesty.ai/v1",
    "futureinfra": "https://futureinfra.ai/v1/ai",
    "opper": "https://api.opper.ai/v3/compat",
    "y_api": "https://api.y-api.bestvirtualgoods.com/v1",
    "onomeo": "https://onomeo.com/v1",
    "runcrate": "https://api.runcrate.ai/v1",
    "llmtr": "https://llmtr.com/v1",
    "cloudgpu": "https://cloudgpu.app/v1",
    "volcengine": "https://ark.cn-beijing.volces.com/api/v3",
    "volcengine_coding_plan": "https://ark.cn-beijing.volces.com/api/coding/v3",
    "byteplus": "https://ark.ap-southeast.bytepluses.com/api/v3",
    "byteplus_coding_plan": "https://ark.ap-southeast.bytepluses.com/api/coding/v3",
    "anthropic": "https://api.anthropic.com/v1",
    "openai": "https://api.openai.com/v1",
    "deepseek": "https://api.deepseek.com",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "dashscope": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "moonshot": "https://api.moonshot.cn/v1",
    "minimax": "https://api.minimax.io/v1",
    "minimax_anthropic": "https://api.minimax.io/anthropic",
    "mistral": "https://api.mistral.ai/v1",
    "xai": "https://api.x.ai/v1",
    "stepfun": "https://api.stepfun.com/v1",
    "xiaomi_mimo": "https://api.xiaomimimo.com/v1",
    "vllm": "",
    "ollama": "http://localhost:11434/v1",
    "lm_studio": "http://localhost:1234/v1",
    "llama_cpp": "http://localhost:8080/v1",
    "lemonade": "http://localhost:13305/api/v1",
    "ovms": "http://localhost:8000/v3",
    "nvidia_nim": "https://integrate.api.nvidia.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "qianfan": "https://qianfan.baidubce.com/v2",
}
_LLM_FORMAT_DEFAULTS = {
    ("y_api", "anthropic"): "https://api.y-api.bestvirtualgoods.com",
    ("minimax", "anthropic"): "https://api.minimax.io/anthropic",
}
_ANTHROPIC_BINDINGS = {"anthropic", "custom_anthropic", "minimax_anthropic"}
_EMBEDDING_DEFAULTS = {
    "openai": "https://api.openai.com/v1/embeddings",
    "mistral": "https://api.mistral.ai/v1/embeddings",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:batchEmbedContents",
    "azure_openai": "",
    "cohere": "https://api.cohere.com/v2/embed",
    "jina": "https://api.jina.ai/v1/embeddings",
    "ollama": "http://localhost:11434/api/embed",
    "vllm": "http://localhost:8000/v1/embeddings",
    "lemonade": "http://localhost:13305/v1/embeddings",
    "siliconflow": "https://api.siliconflow.cn/v1/embeddings",
    "aliyun": "https://dashscope.aliyuncs.com/api/v1/services/embeddings/multimodal-embedding/multimodal-embedding",
    "custom": "",
    "custom_openai_sdk": "",
    "openrouter": "https://openrouter.ai/api/v1/embeddings",
    "opper": "https://api.opper.ai/v3/compat/embeddings",
}
_SUPPORTED_EMBEDDINGS = {
    "openai",
    "mistral",
    "vllm",
    "lemonade",
    "siliconflow",
    "custom",
    "openrouter",
    "opper",
}


def _convert_binding(
    path: Path, owner: dict[str, Any], service: str, location: str, *, fill_url: bool = False
) -> None:
    """Rewrite ``owner``'s retired binding to custom.

    ``fill_url``: only profiles and connections carry an endpoint; overrides, references and
    models fall back to their profile's or connection's, so they must not gain one.
    """
    binding = owner.get("binding") or owner.get("provider")
    if not binding or binding == "custom":
        return
    table = _EMBEDDING_DEFAULTS if service == "embedding" else _LLM_DEFAULTS
    if binding not in table:
        raise ValueError(f"{path}: {location}: unsupported {service} binding {binding!r}")
    if binding == "azure_openai":
        raise ValueError(f"{path}: {location}: azure_openai cannot be represented by custom")
    if service == "embedding" and binding not in _SUPPORTED_EMBEDDINGS:
        raise ValueError(
            f"{path}: {location}: embedding adapter {binding!r} cannot be represented by custom"
        )
    if service != "embedding":
        fmt = str(owner.get("api_format") or "")
        if binding in _ANTHROPIC_BINDINGS:
            owner["api_format"] = "anthropic"
        elif fmt == "anthropic" and (binding, fmt) not in _LLM_FORMAT_DEFAULTS:
            owner["api_format"] = "auto"
        if fill_url and not owner.get("base_url"):
            owner["base_url"] = _LLM_FORMAT_DEFAULTS.get(
                (binding, str(owner.get("api_format") or "")), table[binding]
            )
    elif fill_url and not owner.get("base_url"):
        owner["base_url"] = table[binding]
    owner["binding"] = "custom"
    owner.pop("provider", None)


def _retired_bindings_in(value: Any) -> bool:
    """Whether a retired vendor binding appears anywhere inside ``value``."""
    if isinstance(value, dict):
        return any(
            (
                key in {"binding", "provider"}
                and isinstance(item, str)
                and item not in {"", "custom"}
            )
            or _retired_bindings_in(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_retired_bindings_in(item) for item in value)
    return False


def _require_endpoints(
    path: Path, catalog: dict[str, Any], touched: list[tuple[str, dict[str, Any], str]]
) -> None:
    """Refuse a converted profile that would resolve to no endpoint.

    A retired vendor supplied its endpoint when none was stored; custom has none, so a
    profile that still resolves to an empty base_url would fail later, at the first turn.
    """
    from deeptutor.services.config.provider_links import resolve_profile_provider

    for service_name, profile, location in touched:
        models = [model for model in profile.get("models", []) if isinstance(model, dict)]
        for model in models or [None]:
            resolved = resolve_profile_provider(catalog, service_name, profile, model)
            if not str(resolved.get("base_url") or "").strip():
                raise ValueError(
                    f"{path}: {location}: no endpoint after converting its retired binding; "
                    "set base_url before migrating"
                )


def _account_roots(root: Path) -> list[Path]:
    roots = [root]
    users = root / "users"
    if users.is_symlink():
        raise ValueError(f"Refusing symbolic link: {users}")
    if users.is_dir():
        for user in sorted(users.iterdir()):
            if user.is_symlink():
                raise ValueError(f"Refusing symbolic link: {user}")
            if user.is_dir():
                roots.append(user)
    return roots


def _settings_files(root: Path) -> list[Path]:
    files = []
    for account_root in _account_roots(root):
        if (account_root / "user").is_symlink():
            raise ValueError(f"Refusing symbolic link: {account_root / 'user'}")
        paths = PathService(workspace_root=account_root)
        # Resolve both shared and personal catalogs through the same path
        # service used by the application for each account workspace.
        names = ("model_catalog", "interface")
        for name in names:
            path = paths.get_settings_file(name)
            if any(parent.is_symlink() for parent in (path, *path.parents)):
                raise ValueError(f"Refusing symbolic link in settings path: {path}")
            if path.is_file():
                files.append(path)
    return files


def _retired_document_parsing_files(root: Path) -> list[Path]:
    files = []
    for account_root in _account_roots(root):
        settings_dir = PathService(workspace_root=account_root).get_settings_dir()
        if settings_dir.is_symlink():
            raise ValueError(f"Refusing symbolic link: {settings_dir}")
        for name in ("document_parsing.json", "mineru.json"):
            path = settings_dir / name
            if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
                raise ValueError(f"Refusing symbolic link in settings path: {path}")
            if path.is_file():
                files.append(path)
    return files


def _document_parsing_preview(path: Path, original: bytes) -> str:
    try:
        payload = json.loads(original)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "unreadable JSON; no values displayed"
    if not isinstance(payload, dict):
        return "settings are not an object; no values displayed"
    keys = ("engine", "auto_ocr_fallback", "visual_assets_referenced_blocks_only")
    values = {key: payload[key] for key in keys if key in payload}
    return json.dumps(values, ensure_ascii=False, sort_keys=True)


def _migrated(path: Path, payload: dict[str, Any]) -> dict[str, Any]:
    if path.stem == "model_catalog":
        services = payload.get("services", {})
        if not isinstance(services, dict):
            raise ValueError(f"{path}: services must be an object")
        connection_services: dict[str, set[str]] = {}
        touched: list[tuple[str, dict[str, Any], str]] = []
        for service_name in ("llm", "task", "embedding"):
            service = services.get(service_name, {})
            if not isinstance(service, dict):
                continue
            profiles = service.get("profiles", [])
            if not isinstance(profiles, list):
                continue
            for profile in profiles:
                if not isinstance(profile, dict):
                    continue
                profile_id = profile.get("id", "<missing>")
                loc = f"service {service_name}, profile {profile_id!r}"
                profile_had_url = bool(profile.get("base_url"))
                touched_before = _retired_bindings_in(profile)
                _convert_binding(
                    path, profile, service_name, f"{loc}, binding/provider", fill_url=True
                )
                for i, model in enumerate(profile.get("models", [])):
                    if isinstance(model, dict):
                        model_id = model.get("id", f"<index {i}>")
                        model_binding = model.get("binding") or model.get("provider")
                        if model_binding and model_binding != "custom" and not profile_had_url:
                            raise ValueError(
                                f"{path}: {loc}, model {model_id!r}, binding/provider: "
                                f"{model_binding!r} relied on its vendor endpoint and the "
                                "profile has none; set the profile's base_url first"
                            )
                        _convert_binding(
                            path,
                            model,
                            service_name,
                            f"{loc}, model {model_id!r}, binding/provider",
                        )
                        ref = model.get("provider_ref")
                        if isinstance(ref, dict):
                            _convert_binding(
                                path,
                                ref,
                                service_name,
                                f"{loc}, model {model_id!r}, provider_ref.binding",
                            )
                ref = profile.get("provider_ref")
                if isinstance(ref, dict):
                    _convert_binding(path, ref, service_name, f"{loc}, provider_ref.binding")
                overrides = profile.get("service_overrides")
                if isinstance(overrides, dict):
                    for override_service, override in overrides.items():
                        if override_service in {"llm", "task", "embedding"} and isinstance(
                            override, dict
                        ):
                            _convert_binding(
                                path,
                                override,
                                override_service,
                                f"{loc}, service_overrides.{override_service}.binding",
                                fill_url=not profile_had_url,
                            )
                if touched_before:
                    touched.append((service_name, profile, loc))
                connection_id = profile.get("connection_id")
                if connection_id:
                    connection_services.setdefault(str(connection_id), set()).add(service_name)
                for ref_owner in (
                    profile,
                    *(model for model in profile.get("models", []) if isinstance(model, dict)),
                ):
                    ref = ref_owner.get("provider_ref")
                    if isinstance(ref, dict) and ref.get("connection_id"):
                        connection_services.setdefault(str(ref["connection_id"]), set()).add(
                            service_name
                        )
        for index, connection in enumerate(payload.get("connections", []) or []):
            if not isinstance(connection, dict):
                continue
            connection_id = str(connection.get("id", f"<index {index}>"))
            loc = f"connection {connection_id!r}"
            services_for_connection = connection_services.get(connection_id, set())
            if connection.get("source_service") in {"llm", "task", "embedding"}:
                services_for_connection.add(connection["source_service"])
            overrides = connection.get("service_overrides")
            if isinstance(overrides, dict):
                for override_service, override in overrides.items():
                    if override_service in {"llm", "task", "embedding"} and isinstance(
                        override, dict
                    ):
                        if override.get("binding") or override.get("provider"):
                            _convert_binding(
                                path,
                                override,
                                override_service,
                                f"{loc}, service_overrides.{override_service}.binding",
                                fill_url=not connection.get("base_url"),
                            )
            binding = connection.get("binding") or connection.get("provider")
            if binding:
                if not services_for_connection:
                    services_for_connection = {"llm"}
                defaults = {
                    _EMBEDDING_DEFAULTS.get(binding, "")
                    if svc == "embedding"
                    else _LLM_DEFAULTS.get(binding, "")
                    for svc in services_for_connection
                }
                if not connection.get("base_url") and len(defaults) > 1:
                    raise ValueError(
                        f"{path}: {loc}, binding/provider, base_url: services have different defaults"
                    )
                # Apply protocol clamping once; use a single service only after
                # proving all service-specific empty-URL defaults are identical.
                _convert_binding(
                    path,
                    connection,
                    next(iter(services_for_connection)),
                    f"{loc}, binding/provider",
                    fill_url=True,
                )
        _require_endpoints(path, payload, touched)
        for name in ("imagegen", "videogen"):
            services.pop(name, None)
    elif "enabled_optional_tools" in payload:
        value = payload["enabled_optional_tools"]
        if not isinstance(value, list):
            raise ValueError(f"{path}: enabled_optional_tools must be a list; repair it explicitly")
        payload["enabled_optional_tools"] = [
            name for name in value if isinstance(name, str) and name in USER_TOGGLEABLE_TOOL_NAMES
        ]
    return payload


def _binding_changes(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    changes = []
    for service_name in ("llm", "task", "embedding"):
        profiles = before.get("services", {}).get(service_name, {}).get("profiles", [])
        updated = after.get("services", {}).get(service_name, {}).get("profiles", [])
        if not isinstance(profiles, list) or not isinstance(updated, list):
            continue
        for profile, migrated in zip(profiles, updated, strict=False):
            if not isinstance(profile, dict) or not isinstance(migrated, dict):
                continue
            binding = profile.get("binding") or profile.get("provider")
            if binding and binding != "custom":
                changes.append(f"profile {profile.get('id', '<missing>')}: {binding} -> custom")
    return changes


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _replace(path: Path, payload: dict[str, Any]) -> None:
    before = path.stat()
    descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            try:
                os.fchown(stream.fileno(), before.st_uid, before.st_gid)
            except PermissionError:
                pass  # An unprivileged operator cannot give a file to another owner.
            os.fchmod(stream.fileno(), stat.S_IMODE(before.st_mode))
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.data_root.is_symlink() or not args.data_root.is_dir():
            raise ValueError("--data-root must be an existing directory, not a symbolic link")
        with ExitStack() as stack:
            changes = []
            root = args.data_root.resolve()
            retired_files = set(_retired_document_parsing_files(root))
            for path in (*_settings_files(root), *sorted(retired_files)):
                stream = stack.enter_context(path.open("rb"))
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                original = stream.read()
                payload = json.loads(original)
                if not isinstance(payload, dict):
                    raise ValueError(f"{path}: settings must be an object")
                updated = None if path in retired_files else _migrated(path, json.loads(original))
                if path in retired_files or updated != payload:
                    bindings = [] if updated is None else _binding_changes(payload, updated)
                    changes.append((path, original, updated, bindings))
            if args.apply:
                # Back up every changed file before replacing any of them.
                for path, original, _, _ in changes:
                    backup = path.with_name(f"{path.name}.before-settings-migration.bak")
                    if backup.is_symlink():
                        raise ValueError(f"Refusing symbolic link: {backup}")
                    if backup.exists():
                        if backup.read_bytes() != original:
                            raise ValueError(
                                f"{backup}: existing backup differs; preserve and review it"
                            )
                    else:
                        descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        with os.fdopen(descriptor, "wb") as stream:
                            stream.write(original)
                            stream.flush()
                            os.fsync(stream.fileno())
                        _sync_directory(backup.parent)
                for path, _, updated, binding_changes in changes:
                    if updated is None:
                        path.unlink()
                        _sync_directory(path.parent)
                        print(f"Deleted {path}")
                    else:
                        _replace(path, updated)
                        print(f"Migrated {path}")
                    for change in binding_changes:
                        print(f"  {change}")
            else:
                for path, original, updated, binding_changes in changes:
                    if updated is None:
                        preview = _document_parsing_preview(path, original)
                        print(f"Would delete {path}; stored document-parsing values: {preview}")
                    else:
                        print(f"Would migrate {path}")
                    for change in binding_changes:
                        print(f"  {change}")
            print(f"{len(changes)} files {'changed' if args.apply else 'would change'}")
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
