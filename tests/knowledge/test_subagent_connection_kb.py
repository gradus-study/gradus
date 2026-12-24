# Modified by the Gradus project, 2026.
"""CLI connections retain their generic metadata."""

from __future__ import annotations


def test_register_cli_connection_has_generic_metadata(tmp_path) -> None:
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    manager = KnowledgeBaseManager(base_dir=str(tmp_path / "kbs"))

    manager.register_subagent_connection("MyClaude", "claude_code", cwd="")
    meta = manager.get_metadata("MyClaude")
    assert meta["agent_kind"] == "claude_code"
    # Empty partner_id is dropped from the curated metadata (None-stripped).
    assert "partner_id" not in meta or not meta["partner_id"]
