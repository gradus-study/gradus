# Modified by the Gradus project, 2026.
"""Local conftest for RAG integration tests.

The ``--pipeline`` option must be registered from a conftest (or a real
plugin), not from a test module — otherwise pytest raises
``ValueError: pytest_addoption is only supported from a plugin or conftest``.
"""

from __future__ import annotations

from pathlib import Path
import tempfile

import pytest


class SettingsFixture:
    """Supply a minimal settings tree when the developer config is absent."""

    def __init__(self) -> None:
        self._temporary: tempfile.TemporaryDirectory[str] | None = None
        self._original_roots: tuple[Path, Path] | None = None

    def install(self) -> None:
        from deeptutor.services import config as config_package
        from deeptutor.services.config import loader

        settings_dir = loader.get_runtime_settings_dir(config_package.PROJECT_ROOT)
        if (settings_dir / "main.yaml").is_file():
            return

        self._original_roots = (
            config_package.PROJECT_ROOT,
            loader.PROJECT_ROOT,
        )
        self._temporary = tempfile.TemporaryDirectory(prefix="deeptutor-rag-settings-")
        temporary_root = Path(self._temporary.name)
        fallback_settings = temporary_root / "data" / "user" / "settings"
        fallback_settings.mkdir(parents=True)
        (fallback_settings / "main.yaml").write_text("language: en\n", encoding="utf-8")
        # ``get_agent_params()`` opens ``agents.yaml`` before it can fall back
        # to the shipped defaults, so a settings tree with only ``main.yaml``
        # breaks every later test that reads an agent budget.
        import yaml

        from deeptutor.services.setup.init import DEFAULT_AGENTS_SETTINGS

        (fallback_settings / "agents.yaml").write_text(
            yaml.safe_dump(DEFAULT_AGENTS_SETTINGS, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        config_package.PROJECT_ROOT = temporary_root
        loader.PROJECT_ROOT = temporary_root
        # PathService resolves from the runtime home, not from the config
        # loader, so the fallback settings alone leave the default content
        # workspace missing on a clean checkout. Create the fresh-install tree
        # the application itself would create at first start.
        from deeptutor.multi_user import paths as multi_user_paths
        from deeptutor.services.path_service import PathService

        PathService(workspace_root=multi_user_paths.ADMIN_WORKSPACE_ROOT).ensure_all_directories()

    def restore(self) -> None:
        if self._original_roots is not None:
            from deeptutor.services import config as config_package
            from deeptutor.services.config import loader

            config_package.PROJECT_ROOT, loader.PROJECT_ROOT = self._original_roots
            self._original_roots = None
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None


_SETTINGS_FIXTURE = SettingsFixture()


def pytest_configure(config):
    """Install the fallback before test modules import the knowledge router."""
    del config
    _SETTINGS_FIXTURE.install()


def pytest_unconfigure(config):
    del config
    _SETTINGS_FIXTURE.restore()


def pytest_addoption(parser):
    """Register the ``--pipeline`` CLI option used by the integration tests."""
    parser.addoption(
        "--pipeline",
        action="store",
        default="library_search",
        help="Pipeline to test (e.g. library_search, all)",
    )


@pytest.fixture
def no_catalog_scheduler():
    """Start and end without the process-wide builder of tables of contents."""
    from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
    from deeptutor.services.rag.book_catalog_prebuild import BookCatalogPrebuild

    previous = BookCatalogBuilds._process_default
    BookCatalogPrebuild.reset()
    BookCatalogBuilds._process_default = None
    yield
    BookCatalogPrebuild.reset()
    BookCatalogBuilds._process_default = previous


@pytest.fixture
def disk(monkeypatch):
    """A disk that holds back the files a test names, at the latest until the test ends."""
    from tests._support.slow_disk import SlowDisk

    disk = SlowDisk(monkeypatch)
    yield disk
    disk.answer_all()
