# Modified by the Gradus project, 2026.
"""Context-builder boundary used by the turn executor."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from deeptutor.services.session.protocol import SessionStoreProtocol


class TurnContextAssembler:
    """Create the history/context assembler behind an injectable seam."""

    if TYPE_CHECKING:
        store: SessionStoreProtocol

    def _create_context_builder(self, *, tutoring: bool = False) -> Any:
        if tutoring:
            factory = getattr(self, "_explanation_history_factory", None)
            if factory is None:
                providers = getattr(self, "_composition_providers", None)
                factory = getattr(providers, "explanation_history", None)
            if factory is None:
                raise RuntimeError("Tutoring context requires an explanation-history provider")
            return factory(self.store)
        from deeptutor.services.session.context_builder import ContextBuilder

        return ContextBuilder(self.store)
