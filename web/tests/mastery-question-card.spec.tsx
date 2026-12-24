// Modified by the Gradus project, 2026.
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { MasteryQuestionCard } from "@/components/chat/home/MasteryQuestionCard";
import { initI18n } from "@/i18n/init";
import type { MasteryQuestion } from "@/lib/mastery-question";

initI18n("en");

const question = (overrides: Partial<MasteryQuestion> = {}): MasteryQuestion => ({
  questionId: "q-free",
  prompt: "Explain the difference between precision and recall.",
  questionType: "short",
  objectiveName: "Evaluation metrics",
  difficulty: "medium",
  attempt: 1,
  options: [],
  allowFreeText: true,
  ...overrides,
});

describe("MasteryQuestionCard", () => {
  it("marks an unsent choice, not a retry's earlier answer, for page reloads", async () => {
    const user = userEvent.setup();
    const choice = question({
      questionType: "choice",
      allowFreeText: false,
      options: [{ label: "A", body: "one" }, { label: "B", body: "two" }],
    });
    const grade = { questionId: "q-free", isCorrect: false, result: "partial" as const, final: false, learnerAnswer: "A", correctLabel: "", correctBody: "", explanation: "" };
    const card = (props: Partial<React.ComponentProps<typeof MasteryQuestionCard>>) => (
      <MasteryQuestionCard question={choice} grade={null} answered={false} submittedAnswer="" onSubmit={() => true} {...props} />
    );
    const { container, rerender, unmount } = render(card({}));
    const kept = () => container.querySelector("[data-keep-page]") !== null;
    expect(kept()).toBe(false);
    await user.click(screen.getByRole("button", { name: /two/ }));
    expect(kept()).toBe(true);
    await user.click(screen.getByRole("button", { name: "Submit" }));
    rerender(card({ grade: { ...grade, learnerAnswer: "B" } }));
    expect(kept()).toBe(false);
    rerender(card({ answered: true }));
    expect(kept()).toBe(false);
    unmount();

    const retry = render(card({ grade }));
    expect(retry.container.querySelector("[data-keep-page]")).toBeNull();
    await user.click(screen.getByRole("button", { name: /two/ }));
    expect(retry.container.querySelector("[data-keep-page]")).not.toBeNull();
  });

  it("marks an unsent answer to one part of a group for page reloads", async () => {
    const user = userEvent.setup();
    const parts = ["a", "b"].map((id) => question({ questionId: id, prompt: `Part ${id}` }));
    const { container } = render(
      <MasteryQuestionCard question={question({ questionType: "group", questions: parts })} grade={null} answered={false} submittedAnswer="" onSubmit={() => true} />,
    );
    expect(container.querySelector("[data-keep-page]")).toBeNull();
    await user.type(screen.getByRole("textbox", { name: "Part b" }), "because");
    expect(container.querySelectorAll("[data-keep-page]")).toHaveLength(1);
  });

  it("keeps uncertain grades neutral and sends a source-review challenge", async () => {
    const user = userEvent.setup();
    const onChallenge = vi.fn(() => true);
    render(<MasteryQuestionCard question={question()} grade={{ questionId: "q-free", isCorrect: false, result: "ungraded", learnerAnswer: "ambiguous", correctLabel: "", correctBody: "", explanation: "Source evidence needs clarification." }} answered submittedAnswer="" onSubmit={() => true} onChallenge={onChallenge} />);
    expect(screen.getByText("Ungraded — mastery unchanged")).toBeInTheDocument();
    expect(screen.queryByText("Not quite")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Review or challenge this assessment" }));
    expect(onChallenge).toHaveBeenCalledWith("q-free");
  });
  it("enables submit from a free-text-only question", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn(() => true);
    render(
      <MasteryQuestionCard
        question={question()}
        grade={null}
        answered={false}
        submittedAnswer=""
        onSubmit={onSubmit}
      />,
    );

    const submit = screen.getByRole("button", { name: "Submit" });
    expect(submit).toBeDisabled();

    await user.type(screen.getByRole("textbox"), "Precision measures exactness");
    expect(submit).toBeEnabled();

    await user.click(submit);
    expect(onSubmit).toHaveBeenCalledWith({
      text: "Precision measures exactness",
      answers: [
        {
          questionId: "q-free",
          text: "Precision measures exactness",
        },
      ],
    });
  });

  it("keeps explicit free text working alongside choices", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn(() => true);
    render(
      <MasteryQuestionCard
        question={question({
          questionId: "q-choice",
          options: [{ label: "A", body: "Precision measures exactness" }],
        })}
        grade={null}
        answered={false}
        submittedAnswer=""
        onSubmit={onSubmit}
      />,
    );

    await user.click(screen.getByRole("button", { name: /Answer in my own words/ }));
    await user.type(screen.getByRole("textbox"), "They answer different errors");
    await user.click(screen.getByRole("button", { name: "Submit" }));

    expect(onSubmit).toHaveBeenCalledWith({
      text: "They answer different errors",
      answers: [
        {
          questionId: "q-choice",
          text: "They answer different errors",
        },
      ],
    });
  });
});
