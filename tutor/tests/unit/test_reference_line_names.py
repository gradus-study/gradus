"""The discipline a verdict has on the wire, and the source name a reference line shows."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from plugin.tm.services import citation_sources
from plugin.tm.services.discipline import DisciplineVerdict


@pytest.mark.parametrize("value,expected", [
    ("math", {"main": "math", "source": "jev"}),
    ("medical", {"main": "medical", "source": "jev"}),
    ("medical:clinical", {"main": "medical", "source": "jev", "sub": "clinical"}),
    ("engineering", {"main": "engineering", "source": "jev"}),
    ("cs", {"main": "cs", "source": "jev"}),
    ("physics", {"main": "physics", "source": "jev"}),
    ("chemistry", {"main": "chemistry", "source": "jev"}),
    ("neutral", {"main": "other", "source": "jev"}),
    (None, {"main": "other", "source": "jev"}),
    ("", {"main": "other", "source": "jev"}),
])
def test_discipline_verdict_wire_mapping(value, expected) -> None:
    assert DisciplineVerdict.normalize(value or "", source="jev").to_wire() == expected


def _render(meta):
    owner = SimpleNamespace(
        _loc_cleanup=lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(),
        CIT_MARK_RE=re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]"),
        _bundle_meta={1: meta},
    )
    return citation_sources.render_citations(owner, "正文 [c:1]。", "math")


def test_path_like_first_segment_is_basenamed_without_extension() -> None:
    out = _render({"src": "books/06. 虚构解剖学.pdf; 定义; 0.9; cid"})
    assert '::ref[虚构解剖学]{n="1"}' in out and "定义" not in out and "cid" not in out


def test_web_source_still_uses_hostname() -> None:
    out = _render({"src": "web|https://example.edu/a"})
    assert "example.edu" in out and "（网络）" in out


def test_title_extension_stripped_and_src_fallback_still_strips_ordinal() -> None:
    assert "::ref[textbook-7, p.3" in _render({"src": "x", "title": "textbook-7.pdf", "page": 3})
    out = _render({"src": "dir/06. 虚构解剖学.pdf; 定义; 0.9; cid"})
    assert '::ref[虚构解剖学]{n="1"}' in out


@pytest.mark.parametrize("page", [0, -3, "iv", None, "", 2.5])
def test_invalid_page_omits_page_suffix(page) -> None:
    out = _render({"src": "x", "title": "教材", "page": page})
    assert '::ref[教材]{n="1"}' in out and "p." not in out
