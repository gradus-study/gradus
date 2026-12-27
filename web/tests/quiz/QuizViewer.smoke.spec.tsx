// Modified by the Gradus project, 2026.
import { StrictMode } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { QuizFollowupProvider } from "@/context/QuizFollowupContext";
import QuizViewer from "@/components/quiz/QuizViewer";
import { UnreadablePhotoError } from "@/core/composer/photos";
import type { QuizQuestion } from "@/lib/quiz-types";
import type { QuizJudgeRequest } from "@/lib/quiz-judge";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";

initI18n("en");

const mocks = vi.hoisted(() => ({
  preparePhoto: vi.fn(),
}));

vi.mock("@/core/composer/photos", async (original) => ({
  ...(await original<typeof import("@/core/composer/photos")>()),
  preparePhoto: mocks.preparePhoto,
}));

class FakeJudgeWebSocket {
  static instances: FakeJudgeWebSocket[] = [];
  readyState = 1;
  sent: string[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((ev: { code?: number }) => void) | null = null;

  constructor(public url: string) {
    FakeJudgeWebSocket.instances.push(this);
    queueMicrotask(() => {
      if (!this.closed) this.onopen?.();
    });
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    this.closed = true;
    this.readyState = 3;
  }

  lastPayload(): QuizJudgeRequest | null {
    const raw = this.sent[this.sent.length - 1];
    return raw ? (JSON.parse(raw) as QuizJudgeRequest) : null;
  }

  receive(frame: { type: string; content?: string }) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
}

const choiceQuestion: QuizQuestion = {
  question_id: "q_1",
  question: "What is the capital of France?",
  question_type: "choice",
  options: { A: "Berlin", B: "Paris", C: "Madrid" },
  correct_answer: "B",
  explanation: "Paris is the capital of France.",
  difficulty: "easy",
};

const conceptQuestion: QuizQuestion = {
  question_id: "q_2",
  question: "The Earth is perfectly flat.",
  question_type: "concept",
  correct_answer: "false",
  explanation: "The Earth is an oblate spheroid.",
  difficulty: "easy",
};

const shortAnswerQuestion: QuizQuestion = {
  question_id: "q_3",
  question: "Explain photosynthesis briefly.",
  question_type: "short_answer",
  correct_answer: "Plants convert light into chemical energy.",
  explanation: "Chloroplasts capture light energy.",
  difficulty: "medium",
};

function renderViewer(questions: QuizQuestion[], props: {
  sessionId?: string | null;
  turnId?: string | null;
} = {}) {
  return render(
    <StrictMode>
      <QuizFollowupProvider>
        <QuizViewer
          questions={questions}
          sessionId={props.sessionId ?? null}
          turnId={props.turnId ?? null}
          language="en"
        />
      </QuizFollowupProvider>
    </StrictMode>,
  );
}

let fetchCalls: RecordedFetch[] = [];

beforeEach(() => {
  mocks.preparePhoto.mockReset();
  FakeJudgeWebSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeJudgeWebSocket);

  ({ calls: fetchCalls } = stubFetch((req) => {
    if (req.pathname === "/api/question-notebook/entries/lookup/by-question" && req.method === "GET") {
      return new Response(null, { status: 204 });
    }
    if (req.pathname === "/api/question-notebook/entries/upsert" && req.method === "POST") {
      return jsonResponse({
        id: 11,
        bookmarked: false,
        user_answer_images: [],
      });
    }
    if (/^\/api\/question-notebook\/entries\/\d+$/.test(req.pathname) && req.method === "PATCH") {
      return jsonResponse({ updated: true });
    }
    if (req.pathname === "/api/question-notebook/categories" && req.method === "GET") {
      return jsonResponse([]);
    }
    if (/^\/api\/question-notebook\/entries\/\d+\/categories$/.test(req.pathname) && req.method === "POST") {
      return jsonResponse({ added: true });
    }
    if (req.pathname === "/api/question-notebook/categories" && req.method === "POST") {
      return jsonResponse({ id: 1, name: "new", created_at: 0, entry_count: 0 });
    }
    if (/^\/api\/sessions\/[^/]+\/quiz-results$/.test(req.pathname) && req.method === "POST") {
      return jsonResponse({ recorded: true });
    }
    return undefined;
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("QuizViewer smoke", () => {
  it("renders nothing for an empty question list", () => {
    const { container } = renderViewer([]);
    expect(container.firstChild).toBeNull();
  });

  it("renders the quiz card with question, options and progress (render smoke)", async () => {
    renderViewer([choiceQuestion, conceptQuestion]);
    expect(await screen.findByText("What is the capital of France?")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Berlin/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Paris/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Madrid/ })).toBeInTheDocument();
    expect(screen.getByText("0/2")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^(Unmark|Mark) question$/ })).toBeNull();
    // First question: no previous page, and nothing selected yet.
    expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Check Answer/ })).toBeDisabled();
  });

  it("grades a correct choice answer and shows the explanation (answer → submit → feedback)", async () => {
    const user = userEvent.setup();
    renderViewer([choiceQuestion]);
    await user.click(await screen.findByRole("button", { name: /Paris/ }));
    const submit = screen.getByRole("button", { name: /Check Answer/ });
    expect(submit).toBeEnabled();
    await user.click(submit);

    expect(screen.getByText("Correct")).toBeInTheDocument();
    expect(screen.getByText("Explanation")).toBeInTheDocument();
    expect(await screen.findByText("Paris is the capital of France.")).toBeInTheDocument();
    // Options lock after submission; the action row flips to retry/judge.
    expect(screen.getByRole("button", { name: /Paris/ })).toBeDisabled();
    expect(screen.getByRole("button", { name: /Retry/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /AI Judge/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Check Answer/ })).toBeNull();
  });

  it("marks a wrong choice selection as incorrect and highlights both options", async () => {
    const user = userEvent.setup();
    renderViewer([choiceQuestion]);
    await user.click(await screen.findByRole("button", { name: /Berlin/ }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));

    expect(screen.getByText("Incorrect")).toBeInTheDocument();
    // Correct option turns green, the wrong pick turns red.
    expect(screen.getByRole("button", { name: /Paris/ }).className).toContain(
      "border-green-500",
    );
    expect(screen.getByRole("button", { name: /Berlin/ }).className).toContain(
      "border-red-400",
    );
  });

  it("retry (redo) path clears selection and feedback, then regrades a new answer", async () => {
    const user = userEvent.setup();
    renderViewer([choiceQuestion]);
    await user.click(await screen.findByRole("button", { name: /Paris/ }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    expect(screen.getByText("Correct")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Retry/ }));
    expect(screen.queryByText("Correct")).toBeNull();
    expect(screen.queryByText("Explanation")).toBeNull();
    // Options are interactive again and no selection is carried over.
    const paris = screen.getByRole("button", { name: /Paris/ });
    expect(paris).toBeEnabled();
    expect(paris.className).not.toContain("border-green-500");
    expect(screen.getByRole("button", { name: /Check Answer/ })).toBeDisabled();

    // Redo with a wrong answer and get regraded accordingly.
    await user.click(screen.getByRole("button", { name: /Berlin/ }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    expect(screen.getByText("Incorrect")).toBeInTheDocument();
  });

  it("grades concept (true/false) questions via the canonical answer", async () => {
    const user = userEvent.setup();
    renderViewer([conceptQuestion]);
    await user.click(screen.getByRole("button", { name: "False" }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    expect(screen.getByText("Correct")).toBeInTheDocument();
  });

  it("tracks progress and colors completed chips while navigating", async () => {
    const user = userEvent.setup();
    renderViewer([choiceQuestion, conceptQuestion]);

    await user.click(await screen.findByRole("button", { name: /Paris/ }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    expect(screen.getByText("1/2")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("The Earth is perfectly flat.")).toBeInTheDocument();
    // Chip 1 is no longer current and was graded correct → green tint.
    expect(screen.getByRole("button", { name: "1" }).className).toContain(
      "bg-green-100",
    );
    expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();

    // Chips are also a navigation surface.
    await user.click(screen.getByRole("button", { name: "1" }));
    expect(await screen.findByText("What is the capital of France?")).toBeInTheDocument();
  });

  it("persists each submit and records results once every question is answered", async () => {
    const user = userEvent.setup();
    renderViewer([choiceQuestion, conceptQuestion], {
      sessionId: "session-1",
      turnId: "turn-1",
    });

    // Turn-scoped notebook lookups hydrate prior answers.
    await waitFor(() => {
      expect(
        fetchCalls.some(
          (call) =>
            call.method === "GET" &&
            call.pathname === "/api/question-notebook/entries/lookup/by-question" &&
            call.searchParams.get("session_id") === "session-1" &&
            call.searchParams.get("question_id") === "q_1" &&
            call.searchParams.get("turn_id") === "turn-1",
        ),
      ).toBe(true);
    });

    await user.click(await screen.findByRole("button", { name: /Paris/ }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    await waitFor(() => {
      const upsert = fetchCalls.find(
        (call) => call.method === "POST" && call.pathname === "/api/question-notebook/entries/upsert",
      );
      expect(upsert?.json()).toEqual(
        expect.objectContaining({
          session_id: "session-1",
          turn_id: "turn-1",
          question_id: "q_1",
          user_answer: "B",
          is_correct: true,
        }),
      );
    });

    await user.click(screen.getByRole("button", { name: "Next" }));
    await user.click(screen.getByRole("button", { name: "False" }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));

    await waitFor(() => {
      expect(
        fetchCalls.filter(
          (call) => call.method === "POST" && call.pathname === "/api/sessions/session-1/quiz-results",
        ),
      ).toHaveLength(1);
    });
    const recordCall = fetchCalls.find(
      (call) => call.method === "POST" && call.pathname === "/api/sessions/session-1/quiz-results",
    )!;
    expect(recordCall.json()).toEqual({
      turn_id: "turn-1",
      answers: [
        expect.objectContaining({
          question_id: "q_1",
          question_type: "choice",
          user_answer: "B",
          correct_answer: "B",
          is_correct: true,
        }),
        expect.objectContaining({
          question_id: "q_2",
          question_type: "concept",
          user_answer: "false",
          is_correct: true,
        }),
      ],
    });
  });

  it("stays local-only without a turn id: no notebook or result-report calls", async () => {
    const user = userEvent.setup();
    renderViewer([choiceQuestion], { sessionId: "session-1" });

    await user.click(await screen.findByRole("button", { name: /Paris/ }));
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));

    // Let microtasks settle; none of the API writes may fire.
    await waitFor(() => {
      expect(screen.getByText("Correct")).toBeInTheDocument();
    });
    expect(
      fetchCalls.some((call) => call.pathname.startsWith("/api/question-notebook/entries")),
    ).toBe(false);
    expect(
      fetchCalls.some((call) => call.pathname.endsWith("/quiz-results")),
    ).toBe(false);
  });

  it("streams AI judge feedback into the judgment view", async () => {
    const user = userEvent.setup();
    renderViewer([shortAnswerQuestion]);

    const textarea = screen.getByPlaceholderText("Type your answer...");
    await user.type(textarea, "Light becomes sugar.");
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));

    // Free-text question graded against the reference first (label +
    // tab can both render; at least the reference block must show).
    expect(
      screen.getAllByText("Reference Answer").length,
    ).toBeGreaterThan(0);
    expect(
      screen.getByText("Plants convert light into chemical energy."),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /AI Judge/ }));
    await waitFor(() => expect(FakeJudgeWebSocket.instances).toHaveLength(1));
    const socket = FakeJudgeWebSocket.instances[0];
    await waitFor(() => expect(socket.sent).toHaveLength(1));
    expect(socket.lastPayload()).toEqual(
      expect.objectContaining({
        question: "Explain photosynthesis briefly.",
        question_type: "short_answer",
        user_answer: "Light becomes sugar.",
        language: "en",
      }),
    );

    await waitFor(() => {
      expect(screen.getByText("Judging...")).toBeInTheDocument();
    });
    act(() => {
      socket.receive({ type: "text", content: "Plants use light to build glucose." });
      socket.receive({ type: "done" });
    });
    await waitFor(() => {
      expect(
        screen.getByText("Plants use light to build glucose."),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText("Judging...")).toBeNull();
    // The review block flipped to the judgment tab: the reference
    // section content is hidden (only its tab button remains).
    expect(
      screen.queryByText("Plants convert light into chemical energy."),
    ).toBeNull();
  });

  it("sends the shrunk photos, names one it cannot open and says when all are too large", async () => {
    URL.createObjectURL = () => "blob:photo";
    const user = userEvent.setup({ applyAccept: false });
    const { container } = renderViewer([shortAnswerQuestion]);
    let finish = () => {};
    mocks.preparePhoto.mockImplementation(async (file: File) => {
      if (file.name === "b.heic") throw new UnreadablePhotoError(file.name);
      await new Promise<void>((resolve) => (finish = resolve));
      return new File(["small"], "a.jpg", { type: "image/jpeg" });
    });
    await user.upload(container.querySelector<HTMLInputElement>("input[type=file]")!, [
      new File(["a huge photo"], "a.heic"),
      new File(["odd"], "b.heic", { type: "image/heic" }),
    ]);
    // Text typed meanwhile stays, and the answer waits for its photos.
    await user.type(screen.getByPlaceholderText("Type your answer..."), "see photo");
    expect(screen.getByRole("button", { name: /Check Answer/ })).toBeDisabled();
    await act(async () => finish());
    expect(await screen.findByRole("alert")).toHaveTextContent("cannot open b.heic");
    expect(mocks.preparePhoto).toHaveBeenCalledWith(expect.any(File), 1024 * 1024);

    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    await user.click(screen.getByRole("button", { name: /AI Judge/ }));
    await waitFor(() => expect(FakeJudgeWebSocket.instances).toHaveLength(1));
    const socket = FakeJudgeWebSocket.instances[0];
    await waitFor(() => expect(socket.sent).toHaveLength(1));
    const payload = socket.lastPayload()!;
    expect(payload.user_answer).toBe("see photo");
    expect(payload.user_answer_images).toEqual([
      { base64: btoa("small"), url: null, filename: "a.jpg", mime_type: "image/jpeg" },
    ]);
    const tooLarge = "The photos are too large together. Press Retry, remove some and try again.";
    act(() => socket.receive({ type: "error", content: tooLarge }));
    expect(screen.getByText(tooLarge)).toBeInTheDocument();
  });

  it("closes in-flight judge handles on unmount", async () => {
    const user = userEvent.setup();
    const { unmount } = renderViewer([shortAnswerQuestion]);

    await user.type(screen.getByPlaceholderText("Type your answer..."), "hi");
    await user.click(screen.getByRole("button", { name: /Check Answer/ }));
    await user.click(screen.getByRole("button", { name: /AI Judge/ }));
    await waitFor(() => expect(FakeJudgeWebSocket.instances).toHaveLength(1));

    unmount();
    expect(FakeJudgeWebSocket.instances[0].closed).toBe(true);
  });
});
