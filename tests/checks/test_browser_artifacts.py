"""What a failed browser test publishes holds no session and no password."""

import json
from pathlib import Path
import zipfile

from tests.e2e.clean_artifacts import copy_clean

SESSION = "0123456789abcdef0123456789abcdef"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkZXYifQ.c2lnbmF0dXJl"


def test_sessions_and_the_password_are_taken_out_and_the_rest_stays(tmp_path: Path) -> None:
    source, published = tmp_path / "results", tmp_path / "published"
    failure = source / "stops-the-answer"
    failure.mkdir(parents=True)
    cookies = [
        {"name": "casdoor_session_id", "value": SESSION, "httpOnly": True},
        {"name": "theme", "value": "dark", "httpOnly": False},
    ]
    (source / ".signed-in.json").write_text(json.dumps({"cookies": cookies}))
    (failure / "error-context.md").write_text("typed made-up-password in dark mode")
    (failure / "test-failed-1.png").write_bytes(b"\x89PNG picture")
    with zipfile.ZipFile(failure / "trace.zip", "w") as trace:
        trace.writestr("0.network", f"Cookie: casdoor_session_id={SESSION}; dt_token={TOKEN}")

    copy_clean(source, published, "made-up-password")

    copied = {path.relative_to(published).as_posix() for path in published.rglob("*") if path.is_file()}
    names = ("error-context.md", "test-failed-1.png", "trace.zip")
    assert copied == {f"stops-the-answer/{name}" for name in names}
    failure = published / "stops-the-answer"
    assert (failure / "error-context.md").read_text() == "typed (removed) in dark mode"
    assert (failure / "test-failed-1.png").read_bytes() == b"\x89PNG picture"
    with zipfile.ZipFile(failure / "trace.zip") as trace:
        assert trace.read("0.network") == b"Cookie: casdoor_session_id=(removed); dt_token=(removed)"
