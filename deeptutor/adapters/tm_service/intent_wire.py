"""Search ``intent`` wire object — shape only, never semantics.

The pipeline authority is ``deeptutor.services.rag.pipelines.library_search.intent.RetrievalIntent``: it owns the
``intent_id`` regex and length, the closed ``required_types`` table, de-duplication and stripping. This module
owns the *shape* the wire accepts: three known keys, ``extra="allow"`` so an unknown key is accepted and then
ignored, and ``to_pipeline_mapping()`` — the single place where the wire becomes the pipeline's input.

The published schema is generated from this model, so the ``intent_id`` regex deliberately stays out of it: a
regex in a published schema would freeze a table the pipeline may still grow.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import logging
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

logger = logging.getLogger(__name__)


class RetrievalIntentWire(BaseModel):
    """``intent`` of a search request: ``intent_id`` plus two defaulted fields; unknown keys are tolerated.

    Semantic validity (``intent_id`` pattern, ``required_types`` closed set) is decided by the pipeline's
    :class:`~deeptutor.services.rag.pipelines.library_search.intent.RetrievalIntent`, not here.
    """

    model_config = ConfigDict(extra="allow")

    #: The three contract keys, in contract order; everything else is an ignored unknown key.
    PIPELINE_FIELDS: ClassVar[tuple[str, ...]] = ("intent_id", "intent_text", "required_types")

    intent_id: str
    intent_text: str = ""
    #: A plain literal default (not ``default_factory``) so the published schema states ``"default": []``: the
    #: consumer's generated client and the contract's readers see the same default the model applies.
    required_types: list[str] = []

    def to_pipeline_mapping(self) -> dict[str, Any]:
        """The three contract fields only; unknown keys never reach the pipeline (logged at debug)."""
        ignored = sorted(set(self.model_extra or {}) - set(self.PIPELINE_FIELDS))
        if ignored:
            logger.debug("I2 intent: ignoring unknown keys %s", ", ".join(ignored))
        return {
            "intent_id": self.intent_id,
            "intent_text": self.intent_text,
            "required_types": list(self.required_types),
        }


__all__ = ["RetrievalIntentWire"]
