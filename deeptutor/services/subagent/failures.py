# MIT-licensed project file (not derived from DeepTutor sources).
"""Record a consult that raised."""

from __future__ import annotations

import logging

from deeptutor.services.public_errors import error_text, model_cause
from deeptutor.services.subagent.types import ConsultResult

logger = logging.getLogger(__name__)


def record_failure(result: ConsultResult, exc: Exception, *, kind: str) -> str:
    """Mark ``result`` as failed by ``exc``; return the text to stream to the learner."""
    result.success = False
    result.error = model_cause(exc)
    result.shown_error = error_text(exc)
    logger.warning(
        "%s consult failed: %s, shown as %r", kind, type(exc).__name__, result.shown_error
    )
    return result.shown_error
