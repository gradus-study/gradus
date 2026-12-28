"""Deterministic concept query variants used by library_search recall."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Sequence
import re

from .intent import ChunkType

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


class ConceptVariants:
    """Deterministic query variants (no model call)."""

    DEFINITION_FORMS_CJK = ("{c} 称为", "所谓{c}")
    DEFINITION_FORMS_LATIN = ("{c} is called", "{c} is defined as")
    SUFFIXES = {
        ChunkType.PROOF: ("证明", "proof"),
        ChunkType.EXAMPLE: ("例题", "example"),
        ChunkType.EXERCISE: ("习题", "exercise"),
        ChunkType.THEOREM_STATEMENT: ("定理", "theorem"),
    }

    @classmethod
    def definition_forms(cls, text: str) -> tuple[str, ...]:
        """Return definition forms matching the script of the concept's head term."""
        for char in text:
            if _CJK.match(char):
                return cls.DEFINITION_FORMS_CJK
            if char.isascii() and char.isalpha():
                return cls.DEFINITION_FORMS_LATIN
        return cls.DEFINITION_FORMS_LATIN

    @classmethod
    def of(cls, concept: str, missing: Sequence[str]) -> list[str]:
        text = " ".join(str(concept or "").split())
        if not text:
            return []
        labels = list(missing)
        variants: list[str] = []
        if not labels or ChunkType.DEFINITION in labels:
            variants.extend(form.format(c=text) for form in cls.definition_forms(text))
        for label in labels:
            variants.extend(f"{text} {suffix}" for suffix in cls.SUFFIXES.get(label, ()))
        return list(dict.fromkeys(variants))

    @classmethod
    def need_more(cls, query: str, required_types: Sequence[str]) -> tuple[str, ...]:
        """Return the planner query, definition variants, and type suffix variants."""
        base = " ".join(str(query or "").split())
        forms = [form.format(c=base) for form in cls.definition_forms(base)]
        suffixes = [
            f"{base} {suffix}"
            for label in required_types
            for suffix in cls.SUFFIXES.get(label, ())
        ]
        return tuple(dict.fromkeys([base, *forms, *suffixes]))


__all__ = ["ConceptVariants"]
