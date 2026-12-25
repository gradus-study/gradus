"""Teaching plans in the shape the planner writes them, for tests that need one."""

FILLING = ("notes", "basis", "run")


def item(id_, notes, basis="", run=(), rests_on=(), gist="OUTLINED"):
    """One item, outlined and filled."""
    return {"id": id_, "gist": gist, "from": list(rests_on), "notes": notes, "basis": basis, "run": list(run)}


def assumption(id_, gist, basis="guess"):
    return {"id": id_, "gist": gist, "basis": basis}


def claim(lhs, rhs, op="=", **ranges):
    return {"lhs": lhs, "op": op, "rhs": rhs, "vars": ranges}


def teaching_plan(notes="Samples of $f$ and $f+f_s$ coincide", *, asks=None, **fields):
    """A plan that teaches ``notes`` (one text, or one for each point) and may ask ``asks``."""
    said = [notes] if isinstance(notes, str) else notes
    return {"student": [], "points": [item(str(n), text) for n, text in enumerate(said, 1)],
            "question": item("q1", asks) if asks else None,
            "shape": None, "point_closed": None, "handoff": "none", **fields}


def handed_over(request=None):
    """A plan that gives the turn to academic affairs and teaches nothing."""
    return teaching_plan([], handoff="academic_affairs",
                         **({} if request is None else {"handoff_request": request}))


def outline(plan):
    """What ``write_outline`` takes of a whole plan."""
    def bare(row):
        return {name: value for name, value in row.items() if name not in FILLING}

    return {**plan, "points": [bare(row) for row in plan["points"]],
            "question": bare(plan["question"]) if plan["question"] else None}


def filling(plan):
    """What ``fill_plan`` takes of it."""
    rows = [*plan["points"], *([plan["question"]] if plan["question"] else [])]
    return {"items": [{name: row[name] for name in ("id", *FILLING)} for row in rows]}


def plan_calls(plan):
    """The calls that outline, fill and submit ``plan`` in one reply."""
    fill = filling(plan)
    return [("write_outline", outline(plan)), *([("fill_plan", fill)] if fill["items"] else []), ("submit_plan", {})]


def is_plan(arguments):
    return isinstance(arguments, dict) and "points" in arguments
