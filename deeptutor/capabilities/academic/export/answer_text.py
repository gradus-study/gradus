# MIT-licensed project file (not derived from DeepTutor sources).
"""Plain Markdown from an answer of Gradus's teaching, which marks citations and figures its own way.

The page draws those marks; a file cannot. Citations stay visible as raised numbers that lead to
the list at the end, so a printed copy still says where a statement comes from. The conversion
follows ``web/lib/presentation/to-markdown.ts``.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from deeptutor.capabilities.academic.export.spans import Spans

_ATTRIBUTES = r"(?:\{(?P<attributes>(?:[^{}\"'\n]|\"[^\"\n]*\"|'[^'\n]*')*)\})?"
_LABEL = r"\[(?P<label>(?:[^\[\]\n\\]|\\.|\[[^\[\]\n]*\])*)\]"
_INLINE = re.compile(rf"(?<![:\\]):(?P<name>[A-Za-z][\w-]*){_LABEL}{_ATTRIBUTES}")
_LEAF = re.compile(
    rf"^(?P<indent>[ \t>]*)::(?P<name>[A-Za-z][\w-]*)(?:{_LABEL})?{_ATTRIBUTES}[ \t]*$"
)
_OPEN = re.compile(
    rf"^(?P<indent>[ \t>]*)(?P<fence>:{{3,}})(?P<name>[A-Za-z][\w-]*)(?:{_LABEL})?{_ATTRIBUTES}[ \t]*$"
)
_CLOSE = re.compile(r"^[ \t>]*(?P<fence>:{3,})[ \t]*$")
_ATTRIBUTE = re.compile(r"([A-Za-z][\w-]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s\"'}]+))")


@dataclass(slots=True)
class AnswerText:
    markdown: str
    #: Names of interactive pictures, which exist only on the page.
    interactive: list[str]


def _attributes(raw: str | None) -> dict[str, str]:
    return {
        name: double or single or bare
        for name, double, single, bare in _ATTRIBUTE.findall(raw or "")
    }


def _inline(match: re.Match[str]) -> str:
    label = match["label"]
    if match["name"] != "cite":
        return label
    numbers = ", ".join(part.strip() for part in label.split(","))
    place = _attributes(match["attributes"]).get("loc", "").strip()
    return f"<sup>{_bracketed(f'{numbers}, {place}' if place else numbers)}</sup>"


def _bracketed(text: str) -> str:
    """Brackets that Markdown cannot take for a link and nothing takes for a formula."""
    return f"&#91;{text}&#93;"


def _caption(attributes: dict[str, str], label: str) -> str:
    return "\u3000".join(part for part in (attributes.get("label", ""), label) if part)


def answer_markdown(content: str) -> AnswerText:
    """Rewrite the marks of teaching; code and formulas are left as they are."""
    spans = Spans(content)
    out: list[str] = []
    interactive: list[str] = []
    #: Fence length, indent and closing lines of the containers around the current line.
    around: list[tuple[int, str, str]] = []
    for line in spans.text.split("\n"):
        if opened := _OPEN.match(line):
            indent, attributes = opened["indent"], _attributes(opened["attributes"])
            title, closing = opened["label"] or "", ""
            if opened["name"] == "references":
                heading = f"### {title}" if title else ""
            else:
                caption = _caption(attributes, title)
                heading = f"**{caption}**" if caption else ""
                closing = attributes.get("note", "")
            out += [indent, indent + heading, indent] if heading else [indent]
            around.append((len(opened["fence"]), indent, closing))
        elif (closed := _CLOSE.match(line)) and around and len(closed["fence"]) >= around[-1][0]:
            _, indent, note = around.pop()
            out += [indent, indent + note, indent] if note else [indent]
        elif leaf := _LEAF.match(line):
            indent, label = leaf["indent"], leaf["label"] or ""
            attributes = _attributes(leaf["attributes"])
            if leaf["name"] == "ref":
                number = attributes.get("n")
                start = f"{_bracketed(number)} " if number else ""
                out += [indent, f"{indent}{start}{label}", indent]
            elif leaf["name"] == "figure" and attributes.get("src"):
                alt = re.sub(r"[\[\]\\]", "", label)
                out += [indent, f"{indent}![{alt}](<{attributes['src']}>)", indent]
                for text in (_caption(attributes, label), attributes.get("note", "")):
                    if text:
                        out += [indent + text, indent]
            elif leaf["name"] == "viz":
                interactive.append(spans.restore(label))
                out += [indent, indent + label, indent]
            else:
                out += [indent, indent + (label or line.strip()), indent]
        else:
            out.append(line)
    text = _INLINE.sub(_inline, "\n".join(out))
    return AnswerText(spans.restore(text), interactive)


__all__ = ["AnswerText", "answer_markdown"]
