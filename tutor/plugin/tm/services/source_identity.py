# MIT-licensed project file (not derived from DeepTutor sources).
"""What a retrieved material is to the student (``source_identity`` of ``dt.retrieval_search.v5``).

The search says this and nothing about where a material is kept, so every reader that treats one
material unlike another decides by it.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

#: What a search asks for: something the student brought to discuss, or something to look up for them.
MaterialKind = Literal["from_student", "reference"]

#: The label in front of a source's text, for the planner and the writer.
MODEL_LABELS: Mapping[str, str] = {
    "from_student": "学生这次发来的",
    "course_material": "学生课程用的",
    "own_material": "学生自己的其他资料",
    "public_reference": "公共参考书，不是学生的课本",
    "web": "网上的",
}
ROLE_LABELS: Mapping[str, str] = {
    "question": "题目", "answer": "答案", "question_with_answer": "题目及答案"}

#: The words behind an entry of the reply's reference list: Chinese, English.
_REFERENCE_LABELS: Mapping[str, tuple[str, str]] = {
    "from_student": ("你发的文件", "your file"),
    "course_material": ("你的课程资料", "your course material"),
    "own_material": ("你的其他资料", "your own material"),
    "public_reference": ("公共参考书", "public reference book"),
    "web": ("网络", "web"),
}


def model_label(identity: Any, role: Any) -> str:
    """The label of a source for the models; empty when the search gave neither value."""
    return "·".join(part for part in (MODEL_LABELS.get(str(identity or ""), ""),
                                      ROLE_LABELS.get(str(role or ""), "")) if part)


def reference_label(identity: Any, *, english: bool) -> str:
    """The bracketed words behind a reference entry; empty for a source without an identity."""
    words = _REFERENCE_LABELS.get(str(identity or ""))
    if words is None:
        return ""
    return f" ({words[1]})" if english else f"（{words[0]}）"


def is_book(identity: Any) -> bool:
    """Whether the app can show figures and pages of this source from one of its books.

    A web page and a file of this conversation belong to none.
    """
    return identity not in ("web", "from_student")


__all__ = ["MODEL_LABELS", "MaterialKind", "ROLE_LABELS", "is_book", "model_label", "reference_label"]
