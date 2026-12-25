"""The claims written out in the planner's prompts can be read and calculated as they stand.

The planner copies their form, so an example the calculation cannot read teaches it to write such claims.
"""

import json
import re

import pytest
from plans import claim

from tm.infra.prompt_registry import PromptRegistry
from tm.services.calculation import problem_from_claim, verify
from tm.services.dialogue_planner import SYSTEM_ASSET, wiki_pages

PROMPTS = PromptRegistry()
TEXTS = [PROMPTS.get(SYSTEM_ASSET), *(PROMPTS.get(f"dialogue/planner/wiki/{page}")
                                      for page in wiki_pages(PROMPTS).values())]
_SIDES = r"(\S.*?) (<=|>=|=|<|>) (.*?\S)"

#: Claims given inside a sentence, with the ranges the sentence leaves out.
IN_PROSE = {
    "(x+h)**2 = x**2+2*x*h+h**2": {"x": "real", "h": "real"},
    "101**2 = 10201": {},
    "(1001/10)**2 = 1002001/100": {},
    "abs((11/10)**10 - 2.59374) < 0.000005": {},
    "limit((1+1/n)**n, n, oo) = E": {},
    "integrate(exp(2*t), t, 0, oo) = oo": {},
}
#: The example of a first draft that comes back with this claim failing.
WRONG = claim("mmul(mat([[2,1],[1,2]]), mat([[1],[1]]))", "mat([[1],[1]])")
#: What the texts describe in words: the corrected draft, the half-infinite ranges, the worked cases.
DESCRIBED = [
    claim("mmul(mat([[2,1],[1,2]]), mat([[1],[1]]))", "mat([[3],[3]])"),
    claim("mmul(mat([[2,1],[1,2]]), mat([[1],[-1]]))", "mat([[1],[-1]])"),
    claim("integrate(exp((2-s)*t), t, 0, oo)", "1/(s-2)", s=["interval", 2, "oo"]),
    claim("integrate(exp((2-s)*t), t, 0, oo)", "oo", s=["interval", "-oo", 2, "(]"]),
    claim("8*(4/5)/(3*(3/5)-1) - 3/(3/5)**2", "-1/3"),
    claim("det(mat([[a,b,c],[b,c,a],[c,a,b]]))", "-(a**3+b**3+c**3-3*a*b*c)", a="real", b="real", c="real"),
]


def _ranges(text):
    return dict(part.split(": ", 1) for part in text.split(", ")) if text else {}


def _written():
    """Every claim in the form of a draft or of the plan's JSON."""
    found = []
    for text in TEXTS:
        for lhs, op, rhs, ranges in re.findall(rf"^ *run \d+: {_SIDES}(?:   \((.*)\))?$", text, re.M):
            found.append(claim(lhs, rhs, op, **_ranges(ranges)))
        found += [json.loads(raw) for raw in re.findall(r'\{"lhs":.*?"vars": \{.*?\}\}', text)]
    return found


def _in_prose():
    """Backticked claims; a claim of the plan's own fields, ``x = 1`` in a program, is on no such page."""
    spans = (span for text in TEXTS for line in text.split("\n") if "check.run" in line or "integrate(" in line
             for span in re.findall(r"`([^`]+)`", line))
    return {span for span in spans if re.fullmatch(_SIDES, span)}


def _verdict(raw):
    problem, _rewritten = problem_from_claim(raw)
    return verify(problem).verdict


def test_every_claim_given_in_a_sentence_is_listed_here():
    assert _in_prose() == set(IN_PROSE)


def test_the_example_of_a_wrong_claim_is_wrong():
    assert WRONG in _written() and _verdict(WRONG) == "不成立"


@pytest.mark.parametrize("raw", [
    *(raw for raw in _written() if raw != WRONG),
    *(claim(*(lambda m: (m[1], m[3], m[2]))(re.fullmatch(_SIDES, text)), **ranges)
      for text, ranges in IN_PROSE.items()),
    *DESCRIBED], ids=lambda raw: f"{raw['lhs']} {raw['op']} {raw['rhs']}")
def test_the_claims_of_the_prompts_hold(raw):
    assert _verdict(raw) == "成立"
