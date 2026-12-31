# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from scripts.checks.import_boundaries import metadata_boundary_violations


@pytest.mark.parametrize(
    "source",
    [
        "from deeptutor.access.knowledge_resources import knowledge_metadata_candidates as rows",
        "from deeptutor.services.skill.runtime import skill_metadata_sources",
        "from deeptutor.access.knowledge_resources import knowledge_metadata_candidates as rows",
        "rows = manager.metadata_candidates(root)",
        "rows = manager.tool_metadata_candidates(owner)",
        "rows = catalog.read_metadata()",
        "rows = service.list_skills(strict=True)",
        "rows = service.list_personas(strict=enabled)",
        "read = service.list_skills; alias = read; rows = alias(strict=True)",
        "from deeptutor.services.mcp.config import load_mcp_config as read; read(strict=True)",
        "from deeptutor.access.knowledge_resources import *",
    ],
)
def test_metadata_boundary_rejects_business_bypasses(source):
    assert metadata_boundary_violations(source, "deeptutor.api.routers.resources")


@pytest.mark.parametrize(
    "module,source",
    [
        ("deeptutor.access.casdoor_resources", "catalog.read_metadata()"),
        ("tests.services.test_catalog", "catalog.read_metadata()"),
        ("deeptutor.knowledge.manager", "self.metadata_candidates(root)"),
        ("deeptutor.access.knowledge_resources", "manager.metadata_candidates(root)"),
        ("deeptutor.access.resources", "load_mcp_config(strict=True)"),
        ("deeptutor.api.routers.skills", "service.list_skills()"),
        ("deeptutor.api.routers.skills", "service.list_skills(strict=False)"),
        ("deeptutor.api.routers.persona", "service.list_personas()"),
        ("deeptutor.services.mcp.manager", "load_mcp_config()"),
    ],
)
def test_metadata_boundary_preserves_owner_and_legacy_apis(module, source):
    assert metadata_boundary_violations(source, module) == []


def test_metadata_boundary_owner_exception_is_specific_to_its_api():
    assert metadata_boundary_violations(
        "manager.metadata_candidates(root)",
        "deeptutor.knowledge.manager",
    ) == []
    assert metadata_boundary_violations(
        "catalog.read_metadata()",
        "deeptutor.knowledge.manager",
    )


def test_architecture_boundaries() -> None:
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, str(root / "scripts" / "check_architecture.py"), "--root", str(root)],
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
