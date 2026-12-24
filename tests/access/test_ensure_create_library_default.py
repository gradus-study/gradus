# MIT-licensed project file (not derived from DeepTutor sources).
"""One-shot repair of the default library creation policy.
"""

from copy import deepcopy

import httpx
import pytest

from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.access.casdoor_grants import RuntimeGrantWriter
from scripts.ensure_create_library_default import main
from tests.access.test_casdoor_grants import GrantCasdoor, permission

pytestmark = pytest.mark.usefixtures("http_log_levels")

MODEL = "gradus/model-gradus"


def runtime_writer(server):
    config = Config(
        "http://casdoor.invalid",
        "gradus",
        "application",
        "client-id",
        "client-secret",
        MODEL,
    )
    result = RuntimeGrantWriter.__new__(RuntimeGrantWriter)
    result.config = config
    result.client = CasdoorClient(config, transport=httpx.MockTransport(server))
    return result


def test_missing_policy_dry_run_changes_nothing(capsys):
    other = permission("other", "knowledge_base:admin%3Akb%3Amath", groups=["gradus/all-users"])
    server = GrantCasdoor([other])
    before = deepcopy(server.permissions)

    assert main([], writer_factory=lambda: runtime_writer(server)) == 0

    assert server.permissions == before
    assert "Would add all-users" in capsys.readouterr().out


def test_apply_adds_policy_once_and_preserves_other_policies(capsys):
    other = permission("other", "knowledge_base:admin%3Akb%3Amath", groups=["gradus/all-users"])
    server = GrantCasdoor([other])
    before = deepcopy(server.permissions)

    def factory():
        return runtime_writer(server)

    assert main(["--apply"], writer_factory=factory) == 0
    after_first = deepcopy(server.permissions)
    assert len(after_first) == len(before) + 1
    assert after_first[:-1] == before
    added = after_first[-1]
    assert added["groups"] == ["gradus/all-users"]
    assert added["resources"] == ["system:create-knowledge-base"]
    assert added["actions"] == ["use"]
    assert added["effect"] == "Allow"

    assert main(["--apply"], writer_factory=factory) == 0
    assert server.permissions == after_first
    assert "already present" in capsys.readouterr().out
