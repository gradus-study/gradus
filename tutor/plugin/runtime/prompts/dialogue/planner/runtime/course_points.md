<!-- version: 7 -->
<!-- note: added to the planner's user message, with the `turn_focus` plan field, only when the request carries a ready mastery snapshot; without a course neither is sent. {points}: one line per snapshot point (dialogue_focus.CoursePoints), names and records escaped. -->
<!-- src: each point is reported with its relation and coverage; coverage judged by the explanation side against the objective, and explained is not understood (saying "I got it" shows neither); navigation is recorded as a fact. Labels, limits, one main point per turn, cursor effects and the wire navigation are code (dialogue_focus.py), not written here. "partial when you cannot tell": a wrong `complete` moves the student past a point, a wrong `partial` only keeps them on it. Not leaving a point this turn teaches, or one not started, is code too; `skip` is a planner value, sent on the wire as `next`. The records are worded to match <learning_records> in core. Later points are not in the snapshot. The current point's learning-goal conditions are rendered in {points}; their attainment is not a measure of what has been explained. -->
<course_points>
The student is working through a course. These are the points of its outline up to the place they have reached, with the records of what Gradus has explained to them before:
{points}
</course_points>
<turn_focus>
Academic affairs keeps the student's place in the course from what you report. Add one field to the plan's outline, beside `points`; a fill can give it again, whole:
"turn_focus": {
  "points": [{"label": "kp_0", "relation": "teach or qa", "coverage": "partial or complete", "learner_said": "…", "taught": "…"}],
  "navigation": "stay, next, skip or back"
}
- `points`: the course points above (not the points of your plan) that this turn explains something about, usually one; `[]` when it is about none of them.
- `relation`: `teach` for the point this turn takes the student through, `qa` for one it only answers a question about or fills in on the way.
- `coverage`: `complete` when this turn, with what was explained before, has covered everything the point's objective asks for (its name, when no objective is shown); `partial` while something is left, or when you cannot tell. This is about what has been explained, not whether the student has understood it.
- `learner_said`, `taught`: what the latest message said or asked about the point, and what this turn explains of it. One plain sentence each, no Markdown, in the student's language, at most 120 and 200 characters. These two are the only fields of the outline in the student's language; its gists stay in English.
- `navigation`: `next` when the student asks for the next point (a current point that is not started is itself the next one: teach it); `skip` when they say to pass over the current one; `back` when they want to study again from an earlier point, which moves their place in the course to it (a question about an earlier point is `qa` with `stay`); otherwise `stay`.
- Points after the current one are not listed. When the student moves on past it, judge what to teach from the conversation and the material, and do not claim to know what the course outline calls it.
The report follows the plan. Do not stretch or cut the turn to finish a point.
</turn_focus>
