"""No runtime code reads a mastery_snapshot v2 field or a teaching tier (contract versions
are cut, not bridged). A grep over the shipped code, so a reintroduced read fails CI."""

from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SHIPPED = [p for d in ("plugin", "service") for p in sorted((ROOT / d).rglob("*.py"))]

#: Quoted keys and attribute reads of the fields v3 removed (``knowledge_points``, ``tier``, ``threshold``,
#: ``theta``, ``display_mastery``, ``qualitative_mastery``, ``mastery_levels``) plus the v2 cursor name.
V2_KEYS = re.compile(
    r"""["'](knowledge_points|tier|threshold|theta|display_mastery|qualitative_mastery|mastery_levels|kp_name|"""
    r"""mastery_level|mastery_tier)["']"""
    r"""|\.(knowledge_points|theta|display_mastery|qualitative_mastery|mastery_levels|mastery_tier)\b"""
    r"""|mastery_snapshot\.v[12]\b"""
)
#: Open v4 metadata can transport retired keys, but the service boundary only discards them.
ALLOWED = {("service/tm_service/app.py", "mastery_tier")}


def test_no_shipped_code_reads_a_v2_snapshot_field_or_a_tier():
    hits = []
    for path in SHIPPED:
        rel = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            for match in V2_KEYS.finditer(code):
                name = (
                    next(group for group in match.groups() if group)
                    if any(match.groups())
                    else match.group(0)
                )
                if (rel, name) not in ALLOWED:
                    hits.append(f"{rel}:{number}: {line.strip()}")
    assert hits == []


def test_the_reader_only_accepts_v4():
    from tm.services.snapshot_validation import SNAPSHOT_SCHEMA, SnapshotV4

    assert SNAPSHOT_SCHEMA == "deeptutor.mastery_snapshot.v4"
    fields = set(SnapshotV4.model_fields) | {"schema"}
    for removed in (
        "knowledge_points",
        "tier",
        "threshold",
        "theta",
        "display_mastery",
        "qualitative_mastery",
        "mastery_levels",
        "level",
        "open_question",
        "truncated",
        "name",
    ):
        assert removed not in fields, removed
