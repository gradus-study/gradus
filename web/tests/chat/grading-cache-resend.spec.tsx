import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { readFailedSubmissions, storeFailedSubmission } from "@/core/turn/failed-submissions";
import { jsonResponse } from "@/tests/helpers/boundary";
import { recordToasts } from "@/tests/helpers/toasts";
import { composerText } from "@/tests/helpers/composer-editor";
import {
  cleanupChatPage, commands, goTo, openChat, saveSession, saved, sendFromComposer,
  server, setupChatPage,
} from "./helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

const A = "11111111-1111-4111-8111-111111111111";
const B = "22222222-2222-4222-8222-222222222222";
const upload = "a".repeat(32);
const reviewText = "This message cannot be retried automatically. Copy it, check the conversation for a saved copy, and ask for help before sending it again.";

beforeEach(setupChatPage);
afterEach(cleanupChatPage);

function keep(edit: boolean) {
  const request = (id: string) => ({
    type: "start_turn", protocol_version: "8.0", client_submission_id: id,
    session_id: "s1", content: "My preserved words",
    mastery_answer: null, mastery_skip: null,
    attachments: [{ type: "upload", upload_id: upload }],
  });
  const snapshot = {
    content: "My preserved words", capability: "chat", language: "en",
    enabledTools: [], knowledgeBases: [],
    attachments: [{ type: "file", id: upload, filename: "notes.pdf", upload: true }],
    submissionRequest: request(edit ? A : B),
    ...(edit ? { replacesSubmissionId: A,
      replacementRequest: { ...request(B), edited_message_id: 1 } } : {}),
  };
  if (edit) storeFailedSubmission("s1", {
    submissionId: A, content: "Earlier wording",
    requestSnapshot: { ...snapshot, content: "Earlier wording",
      replacesSubmissionId: undefined, replacementRequest: undefined },
  });
  storeFailedSubmission("s1", {
    submissionId: B, content: "My preserved words", requestSnapshot: snapshot,
  });
  saveSession("s1");
}

it.each([false, true])("the real Resend banner uses causal HTTP recovery (edit: %s)", async (edit) => {
  keep(edit);
  const ordinaryFetch = globalThis.fetch;
  const retries: unknown[] = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/api/sessions/submission-retry")) {
      retries.push(JSON.parse(String(init?.body)));
      return jsonResponse({ status: "started", session_id: "s1", submission_id: `p9-${B}`,
        turn: { id: "recovered", status: "running" } });
    }
    return ordinaryFetch(input, init);
  });
  await openChat("s1");
  fireEvent.click(await screen.findByRole("button", { name: "Resend" }));
  await waitFor(() => expect(retries).toHaveLength(1));
  expect(retries[0]).toMatchObject({
    original_submission_id: B,
    ...(edit ? { predecessor_submission_id: A } : {}),
    request: { content: "My preserved words", client_submission_id: `p9-${B}`,
      attachments: [{ type: "upload", upload_id: upload }] },
  });
  const wire = (retries[0] as { request: Record<string, unknown> }).request;
  expect(Object.hasOwn(wire, "mastery_answer")).toBe(false);
  expect(Object.hasOwn(wire, "mastery_skip")).toBe(false);
  expect(commands("start_turn")).toEqual([]);
});

it.each(["pending", "review_required"])(
  "the recovery banner explains %s without discarding the text or files", async (reason) => {
    keep(false);
    const toasts = recordToasts();
    const ordinaryFetch = globalThis.fetch;
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/api/sessions/submission-retry")) {
        return jsonResponse({ detail: { code: `submission_recovery_${reason}` } }, 409);
      }
      return ordinaryFetch(input, init);
    });
    await openChat("s1");
    fireEvent.click(await screen.findByRole("button", { name: "Resend" }));
    const expected = reason === "pending"
      ? "The earlier send is still being checked. Your copy is kept. Wait a moment, then retry."
      : reviewText;
    await waitFor(() => expect(toasts.messages()).toContain(expected));
    const copy = readFailedSubmissions("s1").at(-1)!;
    expect(copy.content).toBe("My preserved words");
    expect(copy.requestSnapshot).toMatchObject({ attachments: [{ id: upload }] });
    if (reason === "review_required") {
      expect(copy.retryRequiresReview).toBe(true);
      expect(screen.queryByRole("button", { name: "Resend" })).toBeNull();
      expect(screen.getByText(reviewText)).toBeInTheDocument();
    } else {
      expect(screen.getByRole("button", { name: "Resend" })).toBeEnabled();
    }
    expect(commands("start_turn")).toEqual([]);
  },
);

it("an expired recovery attachment stays review-only across refresh and cannot restore an old edit", async () => {
  keep(true);
  saveSession("s1", [saved(1, "user", "Saved original")]);
  const ordinaryFetch = globalThis.fetch;
  const retries: unknown[] = [];
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).endsWith("/api/sessions/submission-retry")) {
      retries.push(JSON.parse(String(init?.body)));
      return jsonResponse({ detail: {
        code: "attachment_unavailable", attachments: [{ type: "upload", upload_id: upload }],
      } }, 409);
    }
    return ordinaryFetch(input, init);
  });
  const mounted = await openChat("s1");
  fireEvent.click(await screen.findByRole("button", { name: "Resend" }));
  await screen.findByText(reviewText);
  expect(readFailedSubmissions("s1").at(-1)).toMatchObject({
    submissionId: `p9-${B}`, content: "My preserved words", retryRequiresReview: true,
    requestSnapshot: { attachments: [{ id: upload }] },
  });
  expect(composerText(screen.getByRole("textbox"))).toBe("");
  expect(commands("start_turn")).toEqual([]);
  mounted.unmount();
  await openChat("s1");
  await screen.findByText(reviewText);
  expect(composerText(screen.getByRole("textbox"))).toBe("");
  expect(screen.queryByRole("button", { name: "Resend" })).toBeNull();
  // After checking the saved conversation, the student explicitly chooses a
  // fresh conversation. The unresolved recovery remains in the original.
  await goTo(null);
  await act(async () => {
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [new File(["x"], "replacement.pdf", { type: "application/pdf" })] },
    });
  });
  await screen.findByRole("button", { name: "Remove replacement.pdf" });
  await sendFromComposer("Checked history; send a fresh message");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
  expect(commands("start_turn")[0]).toMatchObject({
    content: "Checked history; send a fresh message",
    attachments: [{ type: "upload", upload_id: "u-replacement.pdf" }],
  });
  expect(commands("start_turn")[0].edited_message_id).toBeUndefined();
  expect(commands("start_turn")[0].superseded_turn_id).toBeNull();
  expect(commands("start_turn")[0].regenerated_from_message_id).toBeNull();
  expect(commands("start_turn")[0].regenerate).toBe(false);
  expect(retries).toHaveLength(1);
  expect(readFailedSubmissions("s1", true).find((copy) => copy.submissionId === `p9-${B}`))
    .toMatchObject({ content: "My preserved words", retryRequiresReview: true });
});

it.each(["failed", "cancelled"] as const)(
  "ordinary v9 Resend refreshes a saved %s turn when newer messages exist", async (status) => {
    const wire = {
      type: "start_turn", protocol_version: "9.0", client_submission_id: B,
      session_id: "s1", content: "Original question",
    };
    storeFailedSubmission("s1", {
      submissionId: B, content: "Original question", requestSnapshot: {
        content: "Original question", capability: "chat", language: "en",
        enabledTools: [], knowledgeBases: [], submissionRequest: wire,
      },
    });
    saveSession("s1");
    await openChat("s1");
    const resend = await screen.findByRole("button", { name: "Resend" });
    // Another tab has received both the failed turn and a newer conversation.
    saveSession("s1", [
      saved(1, "user", "Original question", null, { metadata: { client_submission_id: B } }),
      saved(2, "assistant", "Partial answer", 1),
      saved(3, "user", "Newer question", 2),
      saved(4, "assistant", "Newer answer", 3),
    ], { status });
    const ordinaryFetch = globalThis.fetch;
    const replacements: string[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (/\/submission-(retry|replacement)$/.test(String(input))) {
        replacements.push(String(input));
      }
      return ordinaryFetch(input, init);
    });
    fireEvent.click(resend);
    await screen.findByText("Newer answer");
    expect(server.sessions.get("s1")!.messages!.map((row) => row.content)).toEqual([
      "Original question", "Partial answer", "Newer question", "Newer answer",
    ]);
    expect(replacements).toEqual([]);
    expect(commands("start_turn")).toEqual([]);
    expect(commands("regenerate")).toEqual([]);
    expect(readFailedSubmissions("s1", true)).toEqual([]);
  },
);
