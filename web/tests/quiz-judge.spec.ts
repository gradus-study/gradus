// MIT-licensed project file (not derived from DeepTutor sources).
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { startQuizJudge, type QuizJudgeRequest } from "@/lib/quiz-judge";

vi.mock("@/lib/api", () => ({ wsUrl: (path: string) => path }));

const sockets: { onopen?: () => void; send: ReturnType<typeof vi.fn>; close: () => void }[] = [];
beforeEach(() => {
  sockets.length = 0;
  vi.stubGlobal(
    "WebSocket",
    class {
      send = vi.fn();
      close = vi.fn();
      constructor() {
        sockets.push(this);
      }
    },
  );
});
afterEach(() => vi.unstubAllGlobals());

const MB = 1024 * 1024;
const request = (question: string, ...photos: number[]): QuizJudgeRequest => ({
  question,
  question_type: "short_answer",
  options: null,
  correct_answer: "",
  explanation: "",
  user_answer: "",
  user_answer_images: photos.map((size) => ({
    base64: "a".repeat(size),
    url: null,
    filename: "a.jpg",
    mime_type: "image/jpeg",
  })),
  language: "zh",
});

it("sends photos that fit in one message", () => {
  const onError = vi.fn();
  startQuizJudge(request("?", 7 * MB, 7 * MB), { onChunk: vi.fn(), onDone: vi.fn(), onError });
  sockets[0].onopen?.();
  expect(sockets[0].send).toHaveBeenCalledOnce();
  expect(onError).not.toHaveBeenCalled();
});

it.each([
  ["photos", request("?", 5 * MB, 5 * MB, 5 * MB)],
  // Three bytes each on the wire.
  ["text beside them", request("题".repeat(MB), 13 * MB)],
])("asks for fewer photos instead of losing the connection: %s", (_what, payload) => {
  const onError = vi.fn();
  const handle = startQuizJudge(payload, { onChunk: vi.fn(), onDone: vi.fn(), onError });
  handle.cancel();
  handle.close();
  expect(sockets).toHaveLength(0);
  expect(onError).toHaveBeenCalledOnce();
  expect(onError).toHaveBeenCalledWith(expect.stringContaining("too large together"));
});
