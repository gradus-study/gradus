# Modified by the Gradus project, 2026.
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from deeptutor.access.account import (
    get_current_user_or_none,
    reset_current_user,
    set_current_user,
)
from deeptutor.multi_user.models import CurrentUser, UserScope
from deeptutor.services.github_source import sync as sync_module
from deeptutor.services.github_source.sync_service import GitHubSourceSyncService


@pytest.mark.asyncio
async def test_periodic_sync_denies_a_deleted_captured_owner(tmp_path, make_user):
    from deeptutor.access import Unauthenticated
    from deeptutor.multi_user.identity import delete_user

    owner = make_user("deleted-sync-owner")
    service = GitHubSourceSyncService(base_dir=str(tmp_path / "kbs"), owner=owner)
    delete_user(owner.username)
    with pytest.raises(Unauthenticated):
        await service._sync_one_cycle()


@pytest.mark.asyncio
async def test_periodic_github_sync_installs_owner_and_restores_ambient(
    monkeypatch, tmp_path: Path, make_user
) -> None:
    owner = make_user("owner")
    ambient = make_user("ambient")
    source = {"id": "source", "enabled": True}

    class _Manager:
        def __init__(self, *, base_dir: str) -> None:
            assert base_dir == str(tmp_path / "kbs")

        def get_all_github_sources(self):
            return [("kb", source)]

        def update_github_source_state(self, **_kwargs) -> None:
            raise AssertionError("sync should succeed")

    async def _sync_source(**_kwargs) -> None:
        assert get_current_user_or_none() == owner

    monkeypatch.setattr("deeptutor.knowledge.manager.KnowledgeBaseManager", _Manager)
    monkeypatch.setattr("deeptutor.services.github_source.sync.sync_source", _sync_source)
    service = GitHubSourceSyncService(base_dir=str(tmp_path / "kbs"), owner=owner)

    token = set_current_user(ambient)
    try:
        await service._sync_one_cycle()
        assert get_current_user_or_none() == ambient
    finally:
        reset_current_user(token)


@pytest.mark.asyncio
@pytest.mark.no_account
async def test_process_github_sync_iterates_accounts_without_ambient_identity(
    monkeypatch, make_user
) -> None:
    first = make_user("first-sync-owner")
    second = make_user("second-sync-owner")
    synced: list[str] = []

    class _Manager:
        def __init__(self, *, base_dir: str) -> None:
            assert get_current_user_or_none() is not None

        def get_all_github_sources(self):
            return [("kb", {"id": "source", "enabled": True})]

        def update_github_source_state(self, **_kwargs) -> None:
            raise AssertionError("sync should succeed")

    async def _sync_source(**_kwargs) -> None:
        user = get_current_user_or_none()
        assert user is not None
        synced.append(user.id)

    monkeypatch.setattr("deeptutor.knowledge.manager.KnowledgeBaseManager", _Manager)
    monkeypatch.setattr("deeptutor.services.github_source.sync.sync_source", _sync_source)
    service = GitHubSourceSyncService()

    assert get_current_user_or_none() is None
    await service._sync_one_cycle()
    assert set(synced) == {first.id, second.id}
    assert get_current_user_or_none() is None


@pytest.mark.asyncio
async def test_incremental_sync_forgets_a_removed_file_catalog_off_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deleted GitHub page must drop its persisted reader TOC on a worker."""
    from deeptutor.services.rag.book_catalog_builds import BookCatalogForget

    base_dir = tmp_path
    raw_dir = base_dir / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    (raw_dir / "old.md").write_text("# old\n", encoding="utf-8")

    def remove(*_args) -> None: ...

    monkeypatch.setattr("deeptutor.knowledge.add_documents.remove_raw_document", remove)
    monkeypatch.setattr(
        sync_module,
        "_filter_markdown_changes",
        lambda changes, _prefix, _glob: changes,
    )

    forgotten: list[tuple[str, Path, str]] = []
    to_thread_calls: list[str] = []

    def forget(name: str, target_base: str | Path, document_key: str) -> None:
        forgotten.append((name, Path(target_base), document_key))

    monkeypatch.setattr(BookCatalogForget, "forget", staticmethod(forget))

    async def run_sync(call, *args):
        to_thread_calls.append(getattr(call, "__name__", type(call).__name__))
        return call(*args)

    monkeypatch.setattr(sync_module, "asyncio", SimpleNamespace(to_thread=run_sync))

    class Client:
        async def compare_commits(self, _repo, _old_sha, _new_sha):
            return [SimpleNamespace(path="old.md", status="removed")]

    result = await sync_module._incremental_sync(
        Client(),
        "kb",
        raw_dir,
        "owner/repo",
        "main",
        "",
        "*",
        "old-sha",
        "new-sha",
        str(base_dir),
    )

    assert result.files_removed == 1
    assert forgotten == [("kb", base_dir, "old.md")]
    assert to_thread_calls == ["remove", "forget"]
