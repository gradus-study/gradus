"""Tests for the lazy public interface of the workspace package."""

from __future__ import annotations

import pytest


def test_workspace_package_rejects_unknown_exports():
    import deeptutor.services.session.workspace_runtime as workspace

    with pytest.raises(AttributeError, match="not_an_export"):
        getattr(workspace, "not_an_export")

def test_session_ports_export_workspace_service(monkeypatch):
    from deeptutor.services.session import workspace_runtime
    from deeptutor.services.session.ports import get_content_workspace_service

    service = object()
    monkeypatch.setattr(workspace_runtime, "get_content_workspace_service", lambda: service)

    assert get_content_workspace_service() is service
