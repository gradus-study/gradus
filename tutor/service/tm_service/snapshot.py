"""Compatibility exports for the plugin-owned snapshot validator."""

from .contracts import PluginModules

_snapshot = PluginModules.load("snapshot_validation.py", "_tm_snapshot_validation")
SNAPSHOT_SCHEMA = _snapshot.SNAPSHOT_SCHEMA
SnapshotV3 = _snapshot.SnapshotV3
SnapshotChecker = _snapshot.SnapshotChecker
