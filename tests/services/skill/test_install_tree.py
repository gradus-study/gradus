# Modified by the Gradus project, 2026.
"""Import policy of ``SkillService.install_tree``."""

from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.services.skill.service import (
    SkillExistsError,
    SkillImportError,
    SkillService,
)

# ── fixtures ──────────────────────────────────────────────────────────────


def _make_package(
    root: Path,
    *,
    frontmatter: str,
    body: str = "Playbook body.",
    extra: dict[str, str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(f"---\n{frontmatter}\n---\n\n{body}\n")
    for rel, content in (extra or {}).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


@pytest.fixture
def svc(tmp_path: Path) -> SkillService:
    return SkillService(root=tmp_path / "skills", builtin_root=None)


# ── install_tree: frontmatter adaptation ────────────────────────────────


def test_install_tree_adapts_frontmatter_and_keeps_references(
    tmp_path: Path, svc: SkillService
) -> None:
    pkg = _make_package(
        tmp_path / "pkg",
        frontmatter=(
            "name: Demo Skill\n"
            "description: Does demo things\n"
            "always: true\n"
            "bins: [git]\n"
            "env: [DEMO_TOKEN]\n"
            "tags: [tool]\n"
            "version: 1.2.0\n"
        ),
        extra={"references/notes.md": "ref body"},
    )
    result = svc.install_tree(pkg)
    assert result.info.name == "demo-skill"
    assert result.skipped == []

    detail = svc.get_detail("demo-skill")
    meta, _ = svc._parse_frontmatter(detail.content)
    assert meta["name"] == "demo-skill"
    # imported skills must never eager-inject themselves
    assert "always" not in meta
    # flat Agent-Skills keys fold into our requires schema
    assert meta["requires"]["bins"] == ["git"]
    assert meta["requires"]["env"] == ["DEMO_TOKEN"]
    assert "bins" not in meta and "env" not in meta
    # unknown extras ride along
    assert meta["version"] == "1.2.0"
    assert svc.read_skill_file("demo-skill", "references/notes.md") == "ref body"


def test_install_tree_merges_flat_keys_into_existing_requires(
    tmp_path: Path, svc: SkillService
) -> None:
    pkg = _make_package(
        tmp_path / "pkg",
        frontmatter=(
            "name: mixed\ndescription: d\nbins: [jq]\nrequires:\n  bins: [git]\n  sandbox: shell\n"
        ),
    )
    svc.install_tree(pkg)
    meta, _ = svc._parse_frontmatter(svc.get_detail("mixed").content)
    assert meta["requires"]["bins"] == ["git", "jq"]
    assert meta["requires"]["sandbox"] == "shell"


def test_install_tree_rename_and_description_fallback(tmp_path: Path, svc: SkillService) -> None:
    pkg = _make_package(tmp_path / "pkg", frontmatter="name: upstream-name")
    with pytest.raises(SkillImportError):
        svc.install_tree(pkg)  # no description anywhere
    result = svc.install_tree(pkg, rename_to="local-name", fallback_description="from registry")
    assert result.info.name == "local-name"
    assert result.info.description == "from registry"


def test_install_tree_conflict_and_force(tmp_path: Path, svc: SkillService) -> None:
    pkg_v1 = _make_package(
        tmp_path / "v1",
        frontmatter="name: demo\ndescription: v1",
        extra={"references/old.md": "old"},
    )
    pkg_v2 = _make_package(tmp_path / "v2", frontmatter="name: demo\ndescription: v2")
    svc.install_tree(pkg_v1)
    with pytest.raises(SkillExistsError):
        svc.install_tree(pkg_v2)
    svc.install_tree(pkg_v2, force=True)
    assert svc.get_detail("demo").description == "v2"
    # replaced wholesale: v1's support file must not survive
    assert "references/old.md" not in svc.list_skill_files("demo")


def test_install_tree_skips_disallowed_files_and_rejects_symlinks(
    tmp_path: Path, svc: SkillService
) -> None:
    pkg = _make_package(
        tmp_path / "pkg",
        frontmatter="name: demo\ndescription: d",
        extra={"references/ok.md": "fine"},
    )
    (pkg / "logo.png").write_bytes(b"\x89PNG")
    result = svc.install_tree(pkg)
    assert ("logo.png", "file type not allowed") in result.skipped
    assert svc.read_skill_file("demo", "references/ok.md") == "fine"

    pkg2 = _make_package(tmp_path / "pkg2", frontmatter="name: demo2\ndescription: d")
    (pkg2 / "link.md").symlink_to(pkg2 / "SKILL.md")
    with pytest.raises(SkillImportError):
        svc.install_tree(pkg2)
    assert not (svc.root / "demo2").exists()  # staged tree never lands


def test_install_tree_requires_skill_md(tmp_path: Path, svc: SkillService) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SkillImportError):
        svc.install_tree(empty)
