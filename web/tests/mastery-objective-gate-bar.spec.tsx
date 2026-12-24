// Modified by the Gradus project, 2026.
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ObjectiveDetail } from "@/components/space/learning/ObjectiveDetail";
import { initI18n } from "@/i18n/init";
import type { ObjectiveReport } from "@/lib/learning-api";

initI18n("en");

function report(overrides: Partial<ObjectiveReport> = {}): ObjectiveReport {
  return {
    id: "kp1",
    name: "Why XOR matters",
    type: "concept",
    module_name: "Module 1",
    status: "learning",
    gate: "quantitative",
    mastered: false,
    assessed_mastered: false,
    mastery_source: "",
    override_note: "",
    mastery: 0.5,
    threshold: 0.8,
    attempts: [
      {
        question_id: "q1",
        prompt: "Why does XOR matter?",
        answer: "it is not linearly separable",
        is_correct: true,
        error_type: "",
        at: 1_700_000_000,
      },
    ],
    correct_count: 1,
    explanation: "",
    review: null,
    errors: [],
    ...overrides,
  };
}

describe("objective gate bar", () => {
  it("reports real progress against the gate for every objective type", () => {
    render(<ObjectiveDetail report={report()} zh={false} />);

    expect(screen.getByText("50%")).toBeTruthy();
    expect(screen.getByText("Quantitative gate: 80%")).toBeTruthy();
  });

  it("fills the bar once the gate opens", () => {
    render(
      <ObjectiveDetail
        report={report({
          mastered: true,
          assessed_mastered: true,
          status: "mastered",
          mastery_source: "system",
          mastery: 1,
        })}
        zh={false}
      />,
    );

    expect(screen.getByText("100%")).toBeTruthy();
  });

  it("keeps showing the learner's explanation on a concept objective", () => {
    render(
      <ObjectiveDetail
        report={report({ explanation: "It is exclusive or." })}
        zh={false}
      />,
    );

    expect(screen.getByText("It is exclusive or.")).toBeTruthy();
  });
});
