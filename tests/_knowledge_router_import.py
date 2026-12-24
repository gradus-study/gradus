"""Import the knowledge router from a clean checkout.

``deeptutor.api.routers.knowledge`` builds a module-level config from
``<runtime-home>/data/user/settings/main.yaml``. ``data/`` is gitignored, so a
fresh worktree has none and importing the router at module scope fails during
collection. Prefer the developer's real settings when present; otherwise point
the loader at a temporary empty settings directory for the import only.
"""

from __future__ import annotations

import importlib
from pathlib import Path
import tempfile
from types import ModuleType
from unittest.mock import patch


def import_knowledge_router() -> ModuleType:
    from deeptutor.services.config import loader

    settings_dir = loader.get_runtime_settings_dir(loader.PROJECT_ROOT)
    if (settings_dir / "main.yaml").is_file():
        return importlib.import_module("deeptutor.api.routers.knowledge")

    with tempfile.TemporaryDirectory(prefix="deeptutor-kb-settings-") as scratch:
        settings_dir = Path(scratch)
        (settings_dir / "main.yaml").write_text("{}\n", encoding="utf-8")
        with patch.object(loader, "get_runtime_settings_dir", return_value=settings_dir):
            return importlib.import_module("deeptutor.api.routers.knowledge")
