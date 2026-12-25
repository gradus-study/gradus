"""Teaching plans in the shape the planner writes them, for tests that need one."""

JUDGE = "Compare with the definition."


def item(id_, say, basis="", run=(), judge=JUDGE):
    return {"id": id_, "say": say, "basis": basis, "check": {"run": list(run), "judge": judge}}


def claim(lhs, rhs, op="=", **ranges):
    return {"lhs": lhs, "op": op, "rhs": rhs, "vars": ranges}


def teaching_plan(say="Samples of $f$ and $f+f_s$ coincide", *, asks=None, **fields):
    """A plan that teaches ``say`` (one text, or one for each point) and may ask ``asks``."""
    said = [say] if isinstance(say, str) else say
    return {"student": [], "points": [item(str(n), text) for n, text in enumerate(said, 1)],
            "question": item("q1", asks) if asks else None,
            "shape": None, "point_closed": None, "handoff": "none", **fields}


def handed_over(request=None):
    """A plan that gives the turn to academic affairs and teaches nothing."""
    return teaching_plan([], handoff="academic_affairs",
                         **({} if request is None else {"handoff_request": request}))


def is_plan(arguments):
    return isinstance(arguments, dict) and "points" in arguments
