# MIT-licensed project file (not derived from DeepTutor sources).
"""A model gives a newly imported book its main discipline and a free-text fine label.

The main discipline is one of the seven course disciplines (``CourseVocabulary.DISCIPLINES``; economics and
other fields outside them are ``other``). It is normalized with ``CandidateMatcher.normalize_discipline``.
The fine label is free text (``fpga``, ``signal`` ...) that only the retrieval query writer reads. Anything
that goes wrong (no model, a timeout, an unreadable reply) gives ``("", "")``, the same as before this
change, so an import never fails on the label; the wait is bounded by ``LABEL_TIMEOUT_S`` and the runner
asks for it off the OCR path.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
from pathlib import Path
import re
from typing import Any

logger = logging.getLogger(__name__)

FRONT_PAGES = 6
FRONT_CHARS = 1200
FINE_MAX_CHARS = 40
LABEL_TIMEOUT_S = 30.0
_EXT = re.compile(r"\.(?:pdf|epub|djvu|md|txt|docx|doc|pptx|html|htm|mobi|azw3|chm)$", re.IGNORECASE)
_JSON = re.compile(r"\{.*\}", re.DOTALL)


class DisciplineLabeler:
    """``label(raw_name, kb_id, ocr_pages_path) -> (main, fine)``; ``complete`` is a sync ``prompt -> reply``."""

    def __init__(self, complete: Callable[[str], str] | None = None) -> None:
        self._complete = complete

    @staticmethod
    def front_text(ocr_pages_path: Path | str) -> str:
        """The first characters of the book's first pages (title page and contents), for the labelling prompt."""
        try:
            data = json.loads(Path(ocr_pages_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        pages = data.get("pages") if isinstance(data, dict) else None
        if not isinstance(pages, list):
            return ""
        parts: list[str] = []
        for page in pages[:FRONT_PAGES]:
            for element in (page.get("elements") or []) if isinstance(page, dict) else []:
                text = element.get("text") if isinstance(element, dict) else None
                if isinstance(text, str) and text.strip():
                    parts.append(" ".join(text.split()))
            if sum(len(part) for part in parts) >= FRONT_CHARS:
                break
        return " ".join(parts)[:FRONT_CHARS]

    @staticmethod
    def build_prompt(raw_name: str, kb_id: str, front: str) -> str:
        from deeptutor.learning.course_models import CourseVocabulary

        return "\n".join(
            [
                "Label this book for a textbook retrieval system.",
                "main: exactly one of " + ", ".join(CourseVocabulary.DISCIPLINES)
                + " (fields outside the first six, such as economics or law, are other).",
                f"fine: a short free-text subject label of at most {FINE_MAX_CHARS} characters (for example "
                "fpga, signal, anatomy, linear_algebra); no spaces.",
                'Return JSON only: {"main": "...", "fine": "..."}.',
                f"File name: {_EXT.sub('', str(raw_name))[:200]}",
                f"Knowledge base: {str(kb_id)[:80]}",
                f"Front matter: {front}",
            ]
        )

    @staticmethod
    def parse_reply(raw: Any) -> tuple[str, str]:
        """``(main, fine)`` of a model reply; ``("", "")`` when it cannot be read."""
        match = _JSON.search(str(raw or ""))
        if match is None:
            return "", ""
        try:
            payload = json.loads(match.group(0))
        except ValueError:
            return "", ""
        if not isinstance(payload, dict):
            return "", ""
        text = str(payload.get("main") or "").strip().lower()
        if text == "other":
            main = "other"
        else:
            from deeptutor.learning.course_draft import CandidateMatcher

            main = CandidateMatcher.normalize_discipline(text)
        fine = " ".join(str(payload.get("fine") or "").split()).lower().replace(" ", "_")[:FINE_MAX_CHARS]
        return main, fine if main else ""

    @staticmethod
    def _llm_complete() -> Callable[[str], str] | None:
        """``prompt -> reply`` on the app's LLM as configured now; ``None`` without a model.

        The client is resolved on every label: a model configured after start-up, or a new
        model/key after a settings reload, is used by the next import instead of a stale client.
        """
        try:
            from deeptutor.services.llm import get_llm_client

            client = get_llm_client()
        except Exception as exc:  # noqa: BLE001
            logger.info("discipline labelling is off (%s)", type(exc).__name__)
            return None

        async def ask(prompt: str) -> str:
            return str(await asyncio.wait_for(client.complete(prompt), timeout=LABEL_TIMEOUT_S) or "")

        def complete(prompt: str) -> str:
            from .steps import run_async

            return str(run_async(ask(prompt)) or "")

        return complete

    @classmethod
    def build(cls) -> DisciplineLabeler:
        """A labeler that resolves the app's configured LLM on each ``label()`` call.

        Nothing is bound here: a model configured after the OCR runner was installed, or one
        whose model/key changed since, is picked up by the next import. Without a model the
        book stays unlabelled (``("", "")``), as before.
        """
        return cls()

    def label(self, raw_name: str, kb_id: str, ocr_pages_path: Path | str) -> tuple[str, str]:
        try:
            complete = self._complete or self._llm_complete()
            if complete is None:
                return "", ""
            prompt = self.build_prompt(raw_name, kb_id, self.front_text(ocr_pages_path))
            return self.parse_reply(complete(prompt))
        except Exception as exc:  # noqa: BLE001 - an import never fails on its label
            logger.warning("discipline label failed (%s); the book stays unlabelled", type(exc).__name__)
            return "", ""


__all__ = ["DisciplineLabeler"]
