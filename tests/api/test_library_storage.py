# Modified by the Gradus project, 2026.
import os
from pathlib import Path

from fastapi import HTTPException
import pytest

from deeptutor.api.routers import settings


@pytest.mark.asyncio
async def test_library_storage_counts_regular_files(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "knowledge_bases"
    (root / "nested").mkdir(parents=True)
    (root / "first.bin").write_bytes(b"abc")
    (root / "nested" / "second.bin").write_bytes(b"12345")
    monkeypatch.setattr(
        "deeptutor.multi_user.paths.get_account_path_service",
        lambda: type("Paths", (), {"get_knowledge_bases_root": lambda self: root})(),
    )

    assert await settings.get_library_storage() == {"bytes": 8}


@pytest.mark.asyncio
@pytest.mark.parametrize("link_location", ["root", "child"])
async def test_library_storage_refuses_symbolic_links(
    tmp_path: Path, monkeypatch, link_location: str
) -> None:
    root = tmp_path / "knowledge_bases"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    if link_location == "root":
        root.rmdir()
        root.symlink_to(outside, target_is_directory=True)
    else:
        (root / "linked").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(
        "deeptutor.multi_user.paths.get_account_path_service",
        lambda: type("Paths", (), {"get_knowledge_bases_root": lambda self: root})(),
    )

    with pytest.raises(HTTPException) as error:
        await settings.get_library_storage()
    assert error.value.status_code == 503
    assert error.value.detail == "Library storage is temporarily unavailable."


@pytest.mark.asyncio
async def test_library_storage_reports_walk_errors_as_temporarily_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "knowledge_bases"
    root.mkdir()
    monkeypatch.setattr(
        "deeptutor.multi_user.paths.get_account_path_service",
        lambda: type("Paths", (), {"get_knowledge_bases_root": lambda self: root})(),
    )

    def failed_walk(*_args, **kwargs):
        kwargs["onerror"](PermissionError("access denied"))
        return iter(())

    monkeypatch.setattr(os, "walk", failed_walk)
    with pytest.raises(HTTPException) as error:
        await settings.get_library_storage()
    assert error.value.status_code == 503
    assert error.value.__cause__ is not None
    assert isinstance(error.value.__cause__, PermissionError)
