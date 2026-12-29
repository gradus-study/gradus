"""Write learning-objective conditions for five made-up knowledge points with the configured models.

Delete when: the student-model switch is turned on in production (v0.3.0) and this trial's result is recorded in the pull request.

Runs the real condition writer and the independent double-standard check, nothing else, and stores
every model request and answer as JSON lines for later reading. The knowledge points are invented
for this trial; no student data, book text or credentials are read or written.

    DEEPTUTOR_STUDENT_MODEL_ENABLED=true python scripts/objective_conditions_trial.py --out trial.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import time
from typing import Any

from deeptutor.learning import objective_conditions
from deeptutor.learning.models import KnowledgePoint, KnowledgeType

#: Invented points from several fields (none from calculus, which the prompt's own examples use).
POINTS: tuple[dict[str, Any], ...] = (
    {
        "name": "Aliasing when sampling a sinusoid",
        "course": "Signals and Systems",
        "chapter": "Sampling and reconstruction",
        "prerequisites": ["Discrete-time signals", "Frequency of a sinusoid"],
        "goal": "Analyse continuous and discrete-time signals in time and frequency.",
    },
    {
        "name": "Le Chatelier's principle",
        "course": "General Chemistry",
        "chapter": "Chemical equilibrium",
        "prerequisites": ["Equilibrium constant"],
        "goal": "Predict and explain the behaviour of reacting systems.",
    },
    {
        "name": "Recursion with a base case",
        "course": "Introduction to Programming",
        "chapter": "Functions",
        "prerequisites": ["Defining and calling functions"],
        "goal": "Write small correct programs and reason about how they run.",
    },
    {
        "name": "Confidence interval for a mean",
        "course": "Introductory Statistics",
        "chapter": "Estimation",
        "prerequisites": ["Sampling distribution of the mean", "Standard error"],
        "goal": "Draw conclusions about populations from samples.",
    },
    {
        "name": "Torque and rotational equilibrium",
        "course": "College Physics",
        "chapter": "Rotational motion",
        "prerequisites": ["Vector cross product", "Newton's laws"],
        "goal": "Model mechanical systems with forces and energy.",
    },
)


def _recording(out: Path):
    real = objective_conditions.complete_with_config

    async def record(config, *, prompt: str, system_prompt: str, **kwargs: Any) -> str:
        started = time.monotonic()
        answer = await real(config, prompt=prompt, system_prompt=system_prompt, **kwargs)
        with out.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "model": getattr(config, "model", ""),
                        "system": system_prompt,
                        "prompt": prompt,
                        "answer": answer,
                        "seconds": round(time.monotonic() - started, 2),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        return answer

    return record


async def _run(out: Path) -> list[dict[str, Any]]:
    objective_conditions.complete_with_config = _recording(out)
    results = []
    for index, spec in enumerate(POINTS, 1):
        point = KnowledgePoint(
            id=f"trial-{index}",
            name=spec["name"],
            type=KnowledgeType.CONCEPT,
            module_id=f"trial-module-{index}",
        )
        outcome = await objective_conditions.ObjectiveConditions.write(
            point,
            course_name=spec["course"],
            chapter=spec["chapter"],
            prerequisites=spec["prerequisites"],
            course_goal=spec["goal"],
        )
        results.append(
            {
                "point": spec["name"],
                "outcome": outcome,
                "status": point.objective_conditions_status,
                "conditions": point.objective_conditions,
            }
        )
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out", type=Path, required=True, help="JSON lines file for every model call"
    )
    args = parser.parse_args()
    if not objective_conditions.ObjectiveConditions.enabled():
        parser.error("set DEEPTUTOR_STUDENT_MODEL_ENABLED=true for this run")
    results = asyncio.run(_run(args.out))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    calls = sum(1 for _ in args.out.open(encoding="utf-8")) if args.out.exists() else 0
    print(f"model calls: {calls}")
    return 0 if all(r["outcome"] in ("ok", "needs_rewrite") for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
