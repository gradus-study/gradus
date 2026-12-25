<!-- version: 6 -->
<!-- note: every planner tool is named as unavailable, because none can be called in this mode. A plan written as JSON counts as written and submitted (dialogue_planner._Reply.plan_calls): its claims are run and its citations checked as for write_plan, and what fails comes back as text with a request for the whole object again. -->
<!-- why the fields are spelled out here: this mode gets no tool schemas or descriptions, and the core leaves the form of the plan to them. What follows says, for this mode, what the write_plan schema and its descriptions say; nothing can be searched or opened, so there are no source, figure or wiki citations. -->
In this JSON-only mode, open_page, search_material, check_calculation, read_earlier_turn and turn_picture are unavailable, and so are the plan tools: use the resident wiki index without opening pages and plan from the conversation and your own knowledge. Nothing was looked up, so no point presents what it says as what their textbook, or any book, says.

Return the plan as one JSON object and nothing else, with these fields; what there is none of is `null` or `[]`, not a word for it.

- `student`: a list of items, what the plan rests on about the student, one each: what they said or showed, and what you take for granted but cannot see (that they have met a theorem, read a symbol as their course does), marked as a guess. Its `say` is that, and how it decides where the reply starts and how it explains; `basis`, where it comes from; `check.judge`, what in their next message would show it wrong.
- `points`: a list of items, the reply's content in the order it is taught.
- `question`: one item, the closing question, or `null`. Its `say` is what it must find out, not its wording; `check.judge`, how each likely answer changes the next turn.
- `shape`: what the student asked about the reply's length or format, else `null`. `point_closed`: their own words, quoted, when they have just stated correctly what was being taught, else `null`.
- `handoff`: `none`, or `academic_affairs` when the turn is academic affairs' work; then `handoff_request` says in a sentence or two what they want, "this" or "that table" spelled out, and `student` and `points` may be `[]`.

An item is `{"id", "say", "basis", "check": {"run", "judge"}}`, each id different (`s1`, `1`, `q1`).
- `say`: for a point, its part of the reply in note form, with (new: its meaning in a few words) after a term or symbol new to the student.
- `basis`: what it rests on, in a few words: "made up" for an example or numbers of your own, `[point 2]` or `[student s1]` for an item of this plan.
- `check.run`: what can be calculated, as claims the program runs, `[]` when nothing can be. A claim is `{"lhs": "1/10 - 1/5", "op": "=", "rhs": "-1/10", "vars": {}}`: `op` one of `=`, `>`, `>=`, `<`, `<=`; Python syntax, `**` for powers, `mat([[...]])`, `mmul`, `det`, `integrate(f,x,a,b)`, `limit(f,x,a)`, `diff(f,x)`, constants `pi`, `E`, `I`, `oo`; `vars` gives the range of every variable (`real`, `positive`, `complex`, `intpos` or `["interval", a, b]`), `{}` when there is none. A rounded decimal is checked with a bound, `abs(expr - value) < ` half a unit in its last digit.
- `check.judge`: what the rest is judged by, in a short phrase (a definition, a theorem and its conditions, the points it follows from, what the student says next); not the `say` again, and not empty when `run` is `[]`.

Claims are still calculated and citations checked. When something fails, the result comes back to you; return the whole object again with that put right.
