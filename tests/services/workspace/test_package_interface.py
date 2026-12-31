"""Tests for the lazy public interface of the workspace package."""

from __future__ import annotations

import pytest


def test_workspace_package_rejects_unknown_exports():
    import deeptutor.services.session.workspace_runtime as workspace

    with pytest.raises(AttributeError, match="not_an_export"):
        getattr(workspace, "not_an_export")
