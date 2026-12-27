// Modified by the Gradus project, 2026.
import { TRY_AGAIN_LATER } from "@/core/turn/socket";
import { wsUrl } from "@/core/http/client";

export interface QuizJudgeImage {
  /** Base64 of the freshly-picked image (no ``data:`` prefix). */
  base64: string | null;
  /** AttachmentStore URL for a previously persisted image. */
  url: string | null;
  filename: string;
  mime_type: string;
}

export interface QuizJudgeRequest {
  question: string;
  question_type: string;
  options: Record<string, string> | null;
  correct_answer: string;
  explanation: string;
  user_answer: string;
  /** Multi-image list — backend builds a multimodal user message from this. */
  user_answer_images: QuizJudgeImage[];
  language: string;
}

export interface QuizJudgeHandle {
  close: () => void;
  cancel: () => void;
}

export interface QuizJudgeHandlers {
  onStart?: () => void;
  onChunk: (chunk: string) => void;
  onDone: (finalText: string) => void;
  onError: (message: string) => void;
}

/** The server ends the connection at 16 MB (WS_MAX_SIZE); this leaves some room. */
const MAX_MESSAGE_BYTES = 15 * 1024 * 1024;

export function startQuizJudge(
  payload: QuizJudgeRequest,
  handlers: QuizJudgeHandlers,
): QuizJudgeHandle {
  const request = JSON.stringify(payload);
  if (new Blob([request]).size > MAX_MESSAGE_BYTES) {
    handlers.onError("The photos are too large together. Press Retry, remove some and try again.");
    return { close: () => undefined, cancel: () => undefined };
  }
  const ws = new WebSocket(wsUrl("/ws/questions/judge"));
  let buffer = "";
  let finished = false;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;

  const clearIdleTimer = () => {
    if (idleTimer) clearTimeout(idleTimer);
    idleTimer = undefined;
  };

  const armIdleTimer = () => {
    clearIdleTimer();
    idleTimer = setTimeout(() => {
      finalize("error", "AI judge timed out. Please try again.");
    }, 2 * 60_000);
  };

  const finalize = (kind: "done" | "error", message?: string) => {
    if (finished) return;
    finished = true;
    clearIdleTimer();
    if (kind === "done") {
      handlers.onDone(buffer);
    } else {
      handlers.onError(message ?? "AI judge failed.");
    }
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  };

  ws.onopen = () => {
    armIdleTimer();
    try {
      ws.send(request);
    } catch (err) {
      finalize("error", err instanceof Error ? err.message : String(err));
    }
  };

  ws.onmessage = (ev) => {
    armIdleTimer();
    let frame: { type?: string; content?: string };
    try {
      frame = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (frame.type === "started") {
      handlers.onStart?.();
      return;
    }
    if (frame.type === "text" && typeof frame.content === "string") {
      buffer += frame.content;
      handlers.onChunk(frame.content);
      return;
    }
    if (frame.type === "done") {
      finalize("done");
      return;
    }
    if (frame.type === "error") {
      finalize("error", frame.content || "AI judge failed.");
    }
  };

  ws.onerror = () => {
    finalize("error", "AI judge connection error.");
  };

  ws.onclose = ({ code }) => {
    if (!finished) {
      finalize(
        "error",
        code === TRY_AGAIN_LATER
          ? "Access can't be looked up right now. Please try again later."
          : "AI judge connection closed unexpectedly.",
      );
    }
  };

  return {
    close: () => {
      if (!finished) {
        finished = true;
      }
      clearIdleTimer();
      try {
        ws.close();
      } catch {
        /* ignore */
      }
    },
    cancel: () => finalize("error", "AI judgment stopped."),
  };
}

export function readFileAsBase64(
  file: File,
): Promise<{ base64: string; mime: string; name: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = reader.result;
      if (typeof result !== "string") {
        reject(new Error("Failed to read file"));
        return;
      }
      const comma = result.indexOf(",");
      const base64 = comma >= 0 ? result.slice(comma + 1) : result;
      resolve({
        base64,
        mime: file.type || "image/png",
        name: file.name || "answer.png",
      });
    };
    reader.onerror = () =>
      reject(reader.error ?? new Error("Failed to read file"));
    reader.readAsDataURL(file);
  });
}
