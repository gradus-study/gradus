// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import QuizViewer from "@/components/quiz/QuizViewer";
import { QuizFollowupProvider } from "@/context/QuizFollowupContext";
import type { QuizQuestion } from "@/lib/quiz-types";

initI18n("en");

// jsdom does not decode PNG bytes via Image/createImageBitmap; pass the file through.
vi.mock("@/core/composer/photos", async (original) => ({
  ...(await original<typeof import("@/core/composer/photos")>()),
  preparePhoto: async (file: File) => file,
}));

const latexChoiceQuestion: QuizQuestion = {
  question_id: "q_latex",
  question: "Compute $\\int_0^1 x\\,dx$.",
  question_type: "choice",
  options: {
    A: "$\\frac{1}{2}$",
    B: "$\\frac{1}{3}$",
  },
  correct_answer: "A",
  explanation: "By the power rule, $\\frac{x^2}{2}$ gives $\\frac{1}{2}$.",
  difficulty: "easy",
};

const fillBlankQuestion: QuizQuestion = {
  question_id: "q_blank",
  question: "Write the derivative of $\\sin x$.",
  question_type: "fill_in_blank",
  correct_answer: "cos x",
  explanation: "The derivative of sin x is cos x.",
  difficulty: "easy",
};

class MockJudgeSocket {
  static instances: MockJudgeSocket[] = [];
  onopen?: () => void;
  onmessage?: (event: { data: string }) => void;
  onerror?: () => void;
  onclose?: () => void;
  sent: string[] = [];
  close = vi.fn();
  constructor(public url: string) {
    MockJudgeSocket.instances.push(this);
  }
  send(data: string) {
    this.sent.push(data);
  }
}

beforeEach(() => {
  MockJudgeSocket.instances = [];
  vi.stubGlobal("WebSocket", MockJudgeSocket);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ items: [], total: 0 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("QuizViewer behavioral contracts", () => {
  it("marks itself as late-growing chat content and renders LaTeX in options and review", async () => {
    const { container } = render(
      <QuizFollowupProvider>
        <QuizViewer
          questions={[latexChoiceQuestion]}
          sessionId={null}
          turnId={null}
          language="en"
        />
      </QuizFollowupProvider>,
    );

    expect(container.querySelector('[data-chat-grow="quiz"]')).not.toBeNull();
    let optionButtons: HTMLButtonElement[] = [];
    await waitFor(() => {
      optionButtons = [...container.querySelectorAll("button")].filter((button) =>
        Boolean(button.querySelector(".katex")),
      );
      expect(optionButtons.length).toBeGreaterThanOrEqual(2);
    });

    fireEvent.click(optionButtons[0]);
    fireEvent.click(screen.getByText(/Check Answer/).closest("button")!);

    expect(screen.getByText("Correct")).toBeInTheDocument();
    await waitFor(() =>
      expect(container.querySelectorAll(".katex").length).toBeGreaterThanOrEqual(4),
    );
  });

  it("allows attaching an answer image on fill-in-the-blank questions and defers to AI Judge", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <QuizFollowupProvider>
        <QuizViewer
          questions={[fillBlankQuestion]}
          sessionId={null}
          turnId={null}
          language="en"
        />
      </QuizFollowupProvider>,
    );

    const fileInput = container.querySelector(
      'input[type="file"]',
    ) as HTMLInputElement | null;
    expect(fileInput).not.toBeNull();

    const image = new File([new Uint8Array([137, 80, 78, 71])], "work.png", {
      type: "image/png",
    });
    await user.upload(fileInput!, image);

    const submit = screen.getByRole("button", { name: /Check Answer/ });
    await waitFor(() => expect(submit).toBeEnabled());
    await user.click(submit);

    // Image-only fill-in-the-blank answers do not locally mark Correct/Incorrect.
    expect(screen.queryByText("Correct")).toBeNull();
    expect(screen.queryByText("Incorrect")).toBeNull();

    const aiJudge = screen.getByRole("button", { name: /AI Judge/i });
    await user.click(aiJudge);
    await waitFor(() =>
      expect(MockJudgeSocket.instances.length).toBeGreaterThanOrEqual(1),
    );
    expect(MockJudgeSocket.instances[0].url).toContain("/ws/questions/judge");
  });
});
