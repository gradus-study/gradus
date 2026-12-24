"""Prepare signing in to Gradus on a developer's own machine.

Starts a real Casdoor on 127.0.0.1 with one administrator account, so local sign-in and
every permission check take the same path as on a server; there is no switch that skips them.

Passwords and keys are generated here on the first run and kept in ``.env.local``. Running
again reuses them and repairs whatever is missing. Everything it writes is ignored by Git:

    .env.local              settings, readable by the owner only
    .local/dev/casdoor/     the account and applications Casdoor imports on its first start
    .local/dev/home/        the app's data, apart from any other Gradus data on this machine
"""

from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
from string import Template
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
LOCAL = Path("deploy/local")
USERNAME = "dev"
ORGANIZATION = "gradus"
MODEL_ID = "gradus/model-gradus"
STARTUP_SECONDS = 90
RESET = (
    "docker compose --env-file .env.local -f deploy/local/compose.yaml down -v"
    " && rm -rf .env.local .local/dev"
)


class SetupError(RuntimeError):
    """The machine is not in a state this script may change; the message says what to do."""


def read_env(path: Path) -> dict[str, str]:
    """Read ``NAME=value`` lines, quoted the way :func:`write_env` and a shell quote them."""
    if not path.exists():
        return {}
    values = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            raise SetupError(f"{path}:{number} has an unclosed quote.") from None
        if words and words[0] == "export":
            words = words[1:]
        if not words:
            continue
        name, separator, value = words[0].partition("=")
        if not separator or len(words) > 1:
            raise SetupError(f"{path}:{number} is not NAME=value; quote values with spaces.")
        values[name] = value
    return values


def _write_private(path: Path, text: str) -> None:
    """Replace *path* so that no other user can read the new content at any moment."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(descriptor, "w", encoding="utf-8") as stream:
        stream.write(text)
    temporary.replace(path)


def write_env(path: Path, values: Mapping[str, str]) -> None:
    """Add the *values* the file lacks; lines a developer wrote stay as they are."""
    text = (
        path.read_text(encoding="utf-8")
        if path.exists()
        else (
            "# Written by scripts/dev_setup.py for this machine only. Never commit or share it.\n"
        )
    )
    if not text.endswith("\n"):
        text += "\n"
    present = read_env(path)
    for name, value in values.items():
        if name not in present:
            text += f"{name}={shlex.quote(value)}\n"
    _write_private(path, text)


def settings(
    root: Path, saved: Mapping[str, str], *, casdoor_port: int, web_port: int, api_port: int
) -> dict[str, str]:
    """Return the complete settings: what is saved, plus generated values for the rest."""
    web = f"http://localhost:{web_port}"
    # Each checkout has its own accounts, so its container and volume need their own name.
    checkout = hashlib.sha256(str(root).encode()).hexdigest()[:8]
    fresh = {
        "COMPOSE_PROJECT_NAME": f"gradus-dev-{checkout}",
        "DEEPTUTOR_HOME": str(root / ".local/dev/home"),
        # Otherwise anyone on the same network can reach the development backend.
        "BACKEND_HOST": "127.0.0.1",
        "BACKEND_PORT": str(api_port),
        "FRONTEND_PORT": str(web_port),
        "GRADUS_DEV_CASDOOR_PORT": str(casdoor_port),
        "GRADUS_DEV_USERNAME": USERNAME,
        "GRADUS_DEV_PASSWORD": secrets.token_urlsafe(12),
        "CASDOOR_INIT_ADMIN_PASSWORD": secrets.token_urlsafe(24),
        "CASDOOR_PUBLIC_URL": f"http://localhost:{casdoor_port}",
        "CASDOOR_INTERNAL_URL": f"http://127.0.0.1:{casdoor_port}",
        "CASDOOR_ORGANIZATION": ORGANIZATION,
        "CASDOOR_MODEL_ID": MODEL_ID,
        "CASDOOR_APPLICATION": "gradus-app",
        "CASDOOR_CLIENT_ID": secrets.token_hex(10),
        "CASDOOR_CLIENT_SECRET": secrets.token_hex(20),
        "CASDOOR_PROVISION_APPLICATION": "gradus-provision",
        "CASDOOR_PROVISION_CLIENT_ID": secrets.token_hex(10),
        "CASDOOR_PROVISION_CLIENT_SECRET": secrets.token_hex(20),
        "GRADUS_SESSION_SIGNING_KEY": secrets.token_urlsafe(48),
        "GRADUS_OIDC_STATE_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "GRADUS_OIDC_REDIRECT_URI": web + "/api/auth/oidc/callback",
        "GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI": web + "/api/auth/oidc/logout/callback",
        "GRADUS_BROWSER_ORIGINS": web,
    }
    return fresh | dict(saved)


def check_target(environ: Mapping[str, str], values: Mapping[str, str]) -> None:
    """Refuse when the shell or ``.env.local`` points at a Casdoor this script did not start.

    Raises:
        SetupError: An address is set to anything but this script's own local Casdoor.
    """
    port = values["GRADUS_DEV_CASDOOR_PORT"]
    expected = {
        "CASDOOR_PUBLIC_URL": f"http://localhost:{port}",
        "CASDOOR_INTERNAL_URL": f"http://127.0.0.1:{port}",
    }
    for name, local in expected.items():
        for source, found in (("the environment", environ.get(name)), (".env.local", values[name])):
            if found and found.rstrip("/") != local:
                raise SetupError(
                    f"{name} in {source} is not {local}. This script creates accounts and"
                    " policies, so it only works on the local Casdoor it starts. Unset it,"
                    " or use a fresh shell."
                )


def check_home(home: Path) -> None:
    """Refuse a data directory whose accounts were not created by this script.

    Raises:
        SetupError: The directory holds accounts, and the local one is not among them.
    """
    try:
        accounts = json.loads((home / "data/system/auth/users.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    if accounts and USERNAME not in accounts:
        raise SetupError(
            f"{home} already holds other accounts. Local data must stay apart from real data;"
            " remove DEEPTUTOR_HOME from .env.local to use a new directory."
        )


def render_init_data(template: str, values: Mapping[str, str]) -> str:
    """Fill the organization, applications and account that Casdoor imports once."""
    rendered = Template(template).substitute(
        WEB_PORT=values["FRONTEND_PORT"],
        APP_CLIENT_ID=values["CASDOOR_CLIENT_ID"],
        APP_CLIENT_SECRET=values["CASDOOR_CLIENT_SECRET"],
        PROVISION_CLIENT_ID=values["CASDOOR_PROVISION_CLIENT_ID"],
        PROVISION_CLIENT_SECRET=values["CASDOOR_PROVISION_CLIENT_SECRET"],
        USERNAME=values["GRADUS_DEV_USERNAME"],
        PASSWORD=values["GRADUS_DEV_PASSWORD"],
    )
    json.loads(rendered)
    return rendered


def start_casdoor(root: Path, values: Mapping[str, str]) -> None:
    """Start the container, or leave the running one alone when nothing changed."""
    engine = shutil.which("docker") or shutil.which("podman")
    if engine is None:
        raise SetupError("Docker or Podman is required to run Casdoor; install one and retry.")
    command = [engine, "compose", "--env-file", ".env.local", "-f", str(LOCAL / "compose.yaml")]
    # Values exported in this shell would otherwise win over the file.
    environment = {k: v for k, v in os.environ.items() if k not in values}
    if subprocess.run([*command, "up", "-d"], cwd=root, env=environment, check=False).returncode:
        raise SetupError(
            "Casdoor did not start. If the port is taken, start over with another one:"
            f" {RESET}, then pass --casdoor-port."
        )


def read_account_id(values: Mapping[str, str]) -> str:
    """Wait for Casdoor and return the id it gave the local account.

    Casdoor ignores an id written in the imported file, so it has to be read back.
    """
    import httpx

    deadline = time.monotonic() + STARTUP_SECONDS
    credentials = (values["CASDOOR_CLIENT_ID"], values["CASDOOR_CLIENT_SECRET"])
    account = f"{ORGANIZATION}/{values['GRADUS_DEV_USERNAME']}"
    while time.monotonic() < deadline:
        try:
            response = httpx.get(
                values["CASDOOR_INTERNAL_URL"] + "/api/get-user",
                params={"id": account},
                auth=credentials,
                trust_env=False,
                timeout=3,
            )
            user = response.json().get("data")
            if isinstance(user, dict) and user.get("id"):
                return str(user["id"])
        except (httpx.HTTPError, ValueError, AttributeError):
            pass  # Still starting.
        time.sleep(1)
    raise SetupError(
        f"Casdoor has no account {account} that these settings can read. If .env.local was"
        f" replaced, start over: {RESET}"
    )


def grant_defaults(values: Mapping[str, str]) -> None:
    """Write the permission model and the policies a new deployment starts with."""
    from deeptutor.access.casdoor_translation import translate
    from deeptutor.access.provisioning import MigrationWriter, migration_config
    from scripts.migrate import casdoor_configure_model

    report = io.StringIO()
    with redirect_stdout(report):
        failed = casdoor_configure_model.main(["--apply"])
    if failed:
        raise SetupError(f"Casdoor refused the permission model: {report.getvalue().strip()}")
    administrator = {"id": USERNAME, "username": USERNAME, "role": "admin"}
    wanted = translate([administrator], None, {}).permissions
    writer = MigrationWriter(migration_config(values["CASDOOR_INTERNAL_URL"]))
    try:
        present = {row.get("name") for row in writer.permission_rows()}
        for permission in wanted:
            if permission.name not in present:
                writer.add_permission(permission.object(ORGANIZATION, MODEL_ID), actor="dev_setup")
    finally:
        writer.close()


def record_account(user_id: str) -> None:
    """Give the app its record of the Casdoor account, as an administrator.

    Raises:
        SetupError: The record belongs to an account of an earlier Casdoor database.
    """
    from deeptutor.multi_user.identity import get_user, save_user

    record = get_user(USERNAME)
    if record is None:
        # Not a hash, so no password ever matches it: only Casdoor can sign this account in.
        save_user(USERNAME, "!", role="admin", create_only=True, user_id=user_id)
    elif record["id"] != user_id:
        raise SetupError(f"The app's data belongs to an earlier local Casdoor. Start over: {RESET}")


def set_up(root: Path, *, casdoor_port: int, web_port: int, api_port: int) -> dict[str, str]:
    """Bring local sign-in to a working state and return its settings."""
    env_file = root / ".env.local"
    values = settings(
        root,
        read_env(env_file),
        casdoor_port=casdoor_port,
        web_port=web_port,
        api_port=api_port,
    )
    check_target(os.environ, values)
    check_home(Path(values["DEEPTUTOR_HOME"]))
    template = (root / LOCAL / "casdoor/init_data.template.json").read_text(encoding="utf-8")
    write_env(env_file, values)
    _write_private(root / ".local/dev/casdoor/init_data.json", render_init_data(template, values))
    Path(values["DEEPTUTOR_HOME"]).mkdir(parents=True, exist_ok=True)
    start_casdoor(root, values)
    user_id = read_account_id(values)
    # The app reads its settings when it is imported, so its modules are only imported below,
    # and from this checkout even if another one is installed in the environment.
    os.environ.update(values)
    sys.path.insert(0, str(ROOT))
    grant_defaults(values)
    record_account(user_id)
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--casdoor-port", type=int, default=8002)
    parser.add_argument("--web-port", type=int, default=3782)
    parser.add_argument("--api-port", type=int, default=8001)
    ports = parser.parse_args(argv)
    try:
        values = set_up(ROOT, **vars(ports))
    except SetupError as exc:
        print(f"Local sign-in is not ready. {exc}", file=sys.stderr)
        return 1
    web, api = values["FRONTEND_PORT"], values["BACKEND_PORT"]
    print(
        "Local sign-in is ready.\n\n"
        "Backend:   set -a; . ./.env.local; set +a; python -m deeptutor.api.run_server\n"
        f"Frontend:  cd web && DEEPTUTOR_API_BASE_URL=http://127.0.0.1:{api}"
        f" npm run dev -- -p {web}\n\n"
        f"Open http://localhost:{web} (not 127.0.0.1) and sign in as"
        f" {values['GRADUS_DEV_USERNAME']}.\n"
        "The password is GRADUS_DEV_PASSWORD in .env.local."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
