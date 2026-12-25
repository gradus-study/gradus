"""Values shared by the coordinator and isolated calculation workers."""

from dataclasses import dataclass
from typing import Literal

Verdict = Literal["成立", "不成立", "无法判断"]


@dataclass(frozen=True)
class Evidence:
    engine: str
    verdict: Verdict
    detail: str
    method: str = "symbolic"
    #: Every integral and series of the claim was shown to converge over the whole range.
    defined: bool = False


@dataclass(frozen=True)
class Result:
    verdict: Verdict
    evidence: tuple[Evidence, ...]
