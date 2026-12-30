# Modified by the Gradus project, 2026.
"""Server-side model grant resolution and redacted model views.

Grants carry LLM assignments only (grant v2): embedding and search always
resolve from the deployment's active profiles, so per-user grants for them
were never enforced and are not stored.

Two sources reach an ordinary user, and :func:`redacted_model_access` is the
one place both are resolved: ``admin`` models assigned through a grant, and
the ``personal`` owner-bound profiles the user signed in for themselves (see
:mod:`deeptutor.multi_user.personal_models`). Everything downstream — the
option list, the capability gate, and selection validation — reads that one
function, so the three can never disagree about what a user may use.
"""

from __future__ import annotations

from typing import Any

from deeptutor.access.models import (
    allowed_llm_options as allowed_llm_options,
)
from deeptutor.access.models import (
    apply_allowed_llm_selection as apply_allowed_llm_selection,
)
from deeptutor.access.models import (
    has_capability_access as has_capability_access,
)
from deeptutor.access.models import (
    redacted_model_access as redacted_model_access,
)


def is_owner_bound(profile: dict[str, Any]) -> bool:
    """Whether a profile is tied to the identity of the operator who set it up.

    Owner-bound profiles authenticate one individual's credentials rather than a
    billable team key, so those profiles are never lent to other accounts
    through grants — each user signs in for themselves or goes without.
    """
    return bool(profile.get("owner_bound"))

