# Modified by the Gradus project, 2026.
"""Authenticated multi-user support for DeepTutor.

Local storage uses per-user workspaces under ``data/users/<uid>/``, accounts and
grants under ``data/system/``, per-user SQLite session DBs, and JWT-based auth.
"""

from .models import CurrentUser, UserRecord, UserScope

__all__ = ["CurrentUser", "UserRecord", "UserScope"]
