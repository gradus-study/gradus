# Modified by the Gradus project, 2026.
"""Compatibility imports for the database-owned V1 to V2 migration."""

from pathlib import Path

from deeptutor.learning import db


def mastery_v2_root(learning_root: Path) -> Path:
    return db.mastery_v2_root(learning_root)


def prepare_mastery_v2_root(learning_root: Path) -> Path:
    return db.LearningDatabase.prepare_mastery_v2_root(learning_root)


def _finish_staging_archive(archive_root: Path, staging: Path) -> None:
    db._WorkspaceMigration._finish_staging_archive(archive_root, staging)


__all__ = ["mastery_v2_root", "prepare_mastery_v2_root"]
