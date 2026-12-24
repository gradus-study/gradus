# MIT-licensed project file (not derived from DeepTutor sources).
"""The display label of a published bibliographic record.
"""

from __future__ import annotations

from typing import Any

from .book_meta_merge import _HALF, _record_volumes


class BibDisplayLabel:
    """``display_label`` when present; otherwise the title, with a volume only for books.

    A volume already written into the title is never appended again, including when the
    record's ``volume`` disagrees with it: the title is then the only safe label.
    """

    _VOLUME_KINDS = ("book", "manual", "other")

    @classmethod
    def of(cls, bib: dict[str, Any], fallback_title: str = "") -> str:
        label = str(bib.get("display_label") or "").strip()
        if label:
            return label
        title = str(bib.get("title") or fallback_title or "").strip()
        volume = str(bib.get("volume") or "").strip()
        kind = str(bib.get("kind") or "").strip().casefold()
        if not title or not volume or kind not in cls._VOLUME_KINDS:
            return title
        if _record_volumes(title):
            return title
        return cls.append_volume(title, volume)

    @classmethod
    def append_volume(cls, title: str, volume: str, *, cjk: bool | None = None) -> str:
        """Append a volume using the display convention for the title's script."""
        use_cjk = cls._cjk(title) if cjk is None else cjk
        if use_cjk:
            suffix = f" {volume}册" if volume in _HALF else f" 第{volume}卷"
        else:
            suffix = f", Vol. {volume}"
        return f"{title}{suffix}"

    @staticmethod
    def _cjk(text: str) -> bool:
        return any("\u3400" <= char <= "\u9fff" for char in text)
