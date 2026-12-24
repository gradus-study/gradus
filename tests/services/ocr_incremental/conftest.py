"""Fixtures for the OCR incremental suite."""

from __future__ import annotations

from pathlib import Path
import shutil
from uuid import uuid4

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def ingest_account(explicit_account):
    yield explicit_account


@pytest.fixture
def on_disk_tmp():
    """A scratch directory outside /tmp, removed after the test.

    ``tmp_path`` lives under /tmp on Linux, and the dry-run script refuses a
    ``--tmp-dir`` under /tmp because the gate writes book-sized temporaries
    there. The repository-local ``.pytest_tmp/`` path is ignored by git.
    The guard resolves symlinks before comparing the path, so this fixture
    assumes the checkout itself is not under /tmp.
    """
    path = REPO_ROOT / ".pytest_tmp" / f"ocr-incremental-{uuid4().hex}"
    path.mkdir(parents=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)
