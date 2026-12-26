"""Teaching plans in the shape the planner writes them, for tests that need one."""

from tm.services.teaching_plan import NAMES_TO_WRITE

FILLING = ("notes",)


def line(note, basis="own knowledge", run=(), **cells):
    """One line of notes."""
    return {"note": note, "basis": basis, "run": list(run), **cells}


def item(id_, notes, basis="own knowledge", run=(), rests_on=(), gist="OUTLINED"):
    """One item, outlined and filled: ``notes`` is its one line, or a list of lines."""
    notes = notes if isinstance(notes, list) else [line(notes, basis, run)] if notes else []
    return {"id": id_, "gist": gist, "from": list(rests_on), "notes": notes}


def cells(notes=None, basis=None, run=None, **others):
    """The cells of an entry that writes one line of notes, or changes the basis or run of the first."""
    if notes is not None:
        others["notes"] = [line(notes, "own knowledge" if basis is None else basis, run or ())] if notes else []
    elif basis is not None or run is not None:
        others["notes"] = [{"line": 1, "note": None, "basis": basis, "run": run}]
    return others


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


def as_written(value):
    """Arguments under the names the planner is given for them."""
    if isinstance(value, list):
        return [as_written(row) for row in value]
    if not isinstance(value, dict):
        return value
    # An assumption about the student has a basis too, whose place among its fields does not matter.
    kept = () if "note" in value else ("basis",)
    return {name if name in kept else NAMES_TO_WRITE.get(name, name): as_written(cell) for name, cell in value.items()}
