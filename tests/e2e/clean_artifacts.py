"""Copy Playwright's screenshots and traces to a directory that may be published, without the sessions in them.

    python tests/e2e/clean_artifacts.py web/test-results DESTINATION

A trace records request headers, and so the cookies of the signed-in browser.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import zipfile

SIGNED_IN = ".signed-in.json"
WEB_TOKEN = re.compile(rb"eyJ[\w-]+\.[\w-]+\.[\w-]*")
REMOVED = b"(removed)"


def clean(content: bytes, secrets: list[bytes]) -> bytes:
    for secret in secrets:
        content = content.replace(secret, REMOVED)
    return WEB_TOKEN.sub(REMOVED, content)


def copy_clean(source: Path, destination: Path, password: str) -> None:
    state = source / SIGNED_IN
    cookies = json.loads(state.read_text(encoding="utf-8"))["cookies"] if state.exists() else []
    # HttpOnly marks the cookies that are sessions; the others are display settings.
    values = [password, *(cookie["value"] for cookie in cookies if cookie["httpOnly"])]
    secrets = [value.encode() for value in values if value]
    for path in source.rglob("*"):
        if not path.is_file() or path == state:
            continue
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix != ".zip":
            target.write_bytes(clean(path.read_bytes(), secrets))
            continue
        with zipfile.ZipFile(path) as old, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as new:
            for name in old.namelist():
                new.writestr(name, clean(old.read(name), secrets))


if __name__ == "__main__":
    copy_clean(Path(sys.argv[1]), Path(sys.argv[2]), os.environ["E2E_PASSWORD"])
