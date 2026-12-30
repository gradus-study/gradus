// Modified by the Gradus project, 2026.
// Sending, replying, retrying and deleting turns updates the transcript, recovery controls and source tabs.
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import {
  admit,
  askUser,
  chat,
  cleanupChatPage,
  commands,
  openChat,
  recorded,
  saveSession,
  saved,
  sendFromComposer,
  server,
  setupChatPage,
  settle,
  shell,
  streamed,
  lastUsedSocket,
  Socket,
  runningTurn,
  type Json,
} from "./helpers/chat-page";
import type { StreamEvent } from "@/core/turn/protocol";
import { storeFailedSubmission } from "@/core/turn/failed-submissions";
import { subscribeNotifications } from "@/lib/notifications";
import type { SessionSummary } from "@/lib/session-api";
import { replaceComposerText } from "@/tests/helpers/composer-editor";
import { jsonResponse } from "@/tests/helpers/boundary";


vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

/** The server answers a reply to its question as `accepted` says. */
const answerReplies = (accepted: boolean) => {
  server.onCommand = (command: Json, socket: Socket) => {
    if (command.type !== "submit_user_reply") return;
    queueMicrotask(() =>
      socket.receive({
        type: "command_ack", command_type: "submit_user_reply", command_id: command.command_id,
        turn_id: command.turn_id, session_id: "s1", accepted,
      }),
    );
  };
};

const done = (turn: string, question: number, parent: number | null = null) =>
  streamed(turn, "done", {
    status: "completed", user_message_id: question, assistant_message_id: question + 1,
    parent_message_id: parent,
  });

/** The tutor's answer to the first question asks the student something back. */
async function tutorAsks({ finished }: { finished: boolean }) {
  await openChat();
  await sendFromComposer("Start");
  await admit("t1");
  await askUser("t1");
  if (finished) await done("t1", 1);
  await screen.findByText("Which one?");
}

describe("ChatWorkspace turns", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it.each([true, false])(
    "a reply to an open question goes to the question when the turn accepts it (turn finished: %s)",
    async (finished) => {
      answerReplies(true);
      await tutorAsks({ finished });
      await sendFromComposer();
      await waitFor(() =>
        expect(commands("submit_user_reply")).toMatchObject([
          { turn_id: "t1", text: "Explain photosynthesis" },
        ]),
      );
      await settle();
      expect(commands("start_turn")).toHaveLength(1);
    },
  );

  it("a refused reply is sent as a new message, keeping what was typed", async () => {
    answerReplies(false);
    await tutorAsks({ finished: true });
    saveSession("s1", [saved(1, "user", "Start"), saved(2, "assistant", "", 1)]);
    await sendFromComposer();
    await waitFor(() => expect(commands("submit_user_reply")).toHaveLength(1));
    await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
    expect(commands("start_turn")[1]).toMatchObject({ content: "Explain photosynthesis" });
  });
  /** A first question was answered and then reworded; the tutor's answer to the new wording asks
   *  something back. The page goes back to the first wording. */
  async function otherVersionAsks({ finished }: { finished: boolean }) {
    await openChat();
    await sendFromComposer("Q");
    await admit("t1");
    await streamed("t1", "content", {}, "A");
    await done("t1", 1);
    saveSession("s1", [saved(1, "user", "Q"), saved(2, "assistant", "A", 1)]);
    fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByDisplayValue("Q"), { target: { value: "Q again" } });
    fireEvent.keyDown(screen.getByDisplayValue("Q again"), { key: "Enter" });
    await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
    await streamed("t2", "session", { session_id: "s1", turn_id: "t2" });
    await askUser("t2");
    if (finished) await done("t2", 3);
    const asking = {
      type: "tool_result", source: "chat", stage: "responding", content: "", turn_id: "t2", seq: 1,
      timestamp: 1, metadata: {
        tool_call_id: "call-1",
        tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which one?" }] } },
      },
    } as unknown as StreamEvent;
    saveSession("s1", [
      saved(1, "user", "Q"),
      saved(2, "assistant", "A", 1),
      saved(3, "user", "Q again"),
      saved(4, "assistant", "", 3, { events: [asking] }),
    ], finished ? {} : { status: "running", active_turn_id: "t2", active_turns: [runningTurn("t2", "s1")] });
    fireEvent.click(await screen.findByRole("button", { name: /previous/i }));
    await screen.findByText("A");
    await settle();
  }

  it.each([
    ["while it waits", false],
    ["after it has asked", true],
  ])("asks a new question below the version on screen, another version %s", async (_, finished) => {
    answerReplies(true);
    const notices: string[] = [];
    const unsubscribe = subscribeNotifications((notice) => void notices.push(notice.message));
    onTestFinished(unsubscribe);
    await otherVersionAsks({ finished });
    // While another version runs, the version on screen cannot be deleted.
    expect(screen.queryByRole("button", { name: "Delete" })).toBeNull();
    await sendFromComposer();
    // The question is not taken for an answer to the other version's question: that version is
    // stopped, and the question goes below the one on screen.
    await waitFor(() => expect(commands("cancel_turn")).toMatchObject([{ turn_id: "t2" }]));
    expect(commands("submit_user_reply")).toEqual([]);
    const { command_id } = commands("cancel_turn")[0];
    // A turn that has already ended is not running any more.
    await act(async () => {
      lastUsedSocket().receive({
        type: "command_ack", command_type: "cancel_turn", command_id, turn_id: "t2",
        session_id: "s1", accepted: !finished, metadata: {},
      });
    });
    if (!finished) {
      await streamed("t2", "done", { status: "cancelled", user_message_id: 3, assistant_message_id: 4 });
    }
    await waitFor(() => expect(commands("start_turn")).toHaveLength(3));
    expect(commands("start_turn")[2]).toMatchObject({
      content: "Explain photosynthesis", parent_message_id: 2,
    });
    // It was a question of its own, not an answer that came too late.
    expect(notices).toEqual([]);
  });

  it("a retried turn names the message it replaces, and the send after it does not", async () => {
    saveSession("s1", [
      saved(1, "user", "Q1"),
      saved(2, "assistant", "A1", 1),
      saved(3, "user", "Q2", 2),
      saved(4, "assistant", "A2", 3),
    ]);
    await openChat("s1");
    const retries = await screen.findAllByRole("button", { name: "Retry" });
    fireEvent.click(retries.at(-1)!);
    await sendFromComposer();
    await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
    expect(commands("start_turn")[0]).toMatchObject({
      content: "Explain photosynthesis", parent_message_id: 2, edited_message_id: 3,
    });

    await admit("t1");
    await streamed("t1", "content", {}, "A2 again");
    saveSession("s1", [
      saved(1, "user", "Q1"),
      saved(2, "assistant", "A1", 1),
      saved(3, "user", "Q2", 2),
      saved(4, "assistant", "A2", 3),
      saved(5, "user", "Explain photosynthesis", 2),
      saved(6, "assistant", "A2 again", 5),
    ], { preferences: { selected_branches: { 2: 5 } } });
    await done("t1", 5, 2);
    await settle();
    await settle();
    await sendFromComposer("And then?");
    await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
    expect(commands("start_turn")[1]).toMatchObject({ content: "And then?", parent_message_id: 6 });
    expect(commands("start_turn")[1]).not.toHaveProperty("edited_message_id");
  });

  it("resumes a saved conversation whose capability is no longer registered as chat", async () => {
    saveSession("old-chat", [saved(1, "user", "Old question")], {
      status: "running",
      active_turn_id: "t1",
      preferences: { capability: "removed-capability" },
      active_turns: [{
        id: "t1", turn_id: "t1", session_id: "old-chat", capability: "removed-capability",
        status: "running", error: "", created_at: 1, updated_at: 1, last_seq: 0,
      }],
    });
    await openChat("old-chat");
    // The running turn keeps its capability until it ends.
    expect(chat.state.isStreaming).toBe(true);
    expect(chat.state.activeCapability).toBe("removed-capability");

    await streamed("t1", "done", { status: "completed", user_message_id: 1, assistant_message_id: 2 }, "", "old-chat");
    await waitFor(() => expect(chat.state.activeCapability).toBeNull());
    await sendFromComposer();
    await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
    expect(commands("start_turn")[0].capability).not.toBe("removed-capability");
  });

  it("renders the empty draft home and bootstraps a new session", async () => {
    await openChat();
    expect(chat.state.sessionId).toBeNull();
    expect(chat.state.sessionKey).toMatch(/^draft/);

    // Empty home: the Gradus wordmark, idle composer; no DeepTutor mark.
    const heading = screen.getByRole("heading", { level: 1 });
    expect(heading).toHaveAccessibleName("Gradus");
    expect(screen.getByRole("button", { name: "Chat mode: Normal mode" })).toBeInTheDocument();
    // The empty home has no starter row and no message transcript yet.
    expect(screen.queryByTestId("starter-suggestions")).toBeNull();
    expect(document.querySelector("[data-chat-scroll-root]")).toBeNull();

    // Header affordances exist; the conversation's own menu (save, export,
    // organize) waits for there to be a conversation.
    expect(screen.getByRole("button", { name: "Conversation actions" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Activity" })).toBeEnabled();

    // The active session is published to the app shell for the sidebar.
    expect(shell.setActiveSessionId).toHaveBeenCalledWith(null);

    await sendFromComposer();
    await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
    expect(commands("start_turn")[0]).toMatchObject({ content: "Explain photosynthesis" });
  });

  it("walks the streaming turn: sent → streaming → done", async () => {
    await openChat();
    await sendFromComposer();
    await admit("t1");
    const scroll = document.querySelector("[data-chat-scroll-root]") as HTMLElement;
    expect(scroll).toHaveAttribute("aria-busy", "true");
    expect(within(scroll).getByText("Explain photosynthesis")).toBeInTheDocument();

    // Stream deltas land on the assistant row.
    await streamed("t1", "content", {}, "Plants convert");
    expect(await within(scroll).findByText("Plants convert")).toBeInTheDocument();

    // The turn settles: streaming flags drop on both surfaces.
    await streamed("t1", "content", {}, " sunlight into sugar.");
    await done("t1", 1);
    await waitFor(() => expect(scroll).not.toHaveAttribute("aria-busy"));
    expect(await within(scroll).findByText("Plants convert sunlight into sugar.")).toBeInTheDocument();
    // No error banner while the turn is healthy.
    expect(screen.queryByRole("alert")).toBeNull();
  });

  /** A message an earlier page could not send, kept in the browser for the conversation. */
  const leftUnsent = (content: string, attachments: Json[] = []) =>
    storeFailedSubmission("s1", {
      content,
      capability: "chat",
      requestSnapshot: { content, capability: "chat", language: "en", attachments },
    });

  it("shows the submission-failure banner and resends from it", async () => {
    saveSession("s1", [saved(1, "user", "Explain photosynthesis"), saved(2, "assistant", "Light.", 1)]);
    leftUnsent("Hello offline");
    const ordinaryFetch = globalThis.fetch;
    const retries: Json[] = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).endsWith("/api/sessions/submission-retry")) {
        const body = JSON.parse(String(init?.body)) as { request: Json };
        retries.push(body.request);
        return jsonResponse({
          status: "started", session_id: "s1", submission_id: body.request.client_submission_id,
          turn: { id: "recovered", status: "running" },
        });
      }
      return ordinaryFetch(input, init);
    });
    await openChat("s1");

    const banner = await screen.findByRole("alert");
    expect(banner).toHaveAttribute("data-submission-error", "true");
    expect(banner).toHaveTextContent("This message was not sent. Please send it again.");
    expect(screen.getByText("Hello offline")).toBeInTheDocument();

    await act(async () => {
      fireEvent.click(within(banner).getByRole("button", { name: "Resend" }));
    });
    await waitFor(() => expect(retries).toHaveLength(1));
    expect(retries[0]).toMatchObject({ content: "Hello offline", parent_message_id: 2 });
    expect(commands("start_turn")).toEqual([]);
  });

  it("explains an unsent message whose files could not be kept and offers no resend", async () => {
    saveSession("s1", [saved(1, "user", "Explain photosynthesis"), saved(2, "assistant", "Light.", 1)]);
    // The browser has no room for the files, so only the words were kept.
    const full = () => {
      throw new DOMException("Storage quota exceeded", "QuotaExceededError");
    };
    vi.spyOn(localStorage, "setItem").mockImplementation(full);
    const keep = sessionStorage.setItem.bind(sessionStorage);
    vi.spyOn(sessionStorage, "setItem").mockImplementation((key, value) =>
      value.length > 500 ? full() : keep(key, value));
    leftUnsent("Hello offline", [{ filename: "large.png", base64: "A".repeat(10_000) }]);
    await openChat("s1");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "This message cannot be retried automatically. Copy it, check the conversation for a saved copy, and ask for help before sending it again.",
    );
    expect(screen.queryByRole("button", { name: "Resend" })).toBeNull();
  });

  it("surfaces a retryable failure when the URL session cannot be loaded", async () => {
    saveSession("s-404", [saved(1, "user", "Kept question")]);
    let reachable = false;
    server.read = async () => {
      if (!reachable) throw new Error("gone");
    };
    const reads = () =>
      recorded.filter((call) => call.pathname === "/api/sessions/s-404" && call.method === "GET");
    await openChat("s-404");

    // Loading overlay first, then the terminal, retryable failure state.
    const retry = await screen.findByRole("button", { name: "Retry" });
    expect(screen.queryByText("Kept question")).toBeNull();
    const failedReads = reads().length;

    reachable = true;
    await act(async () => {
      fireEvent.click(retry);
    });
    await waitFor(() => expect(reads().length).toBeGreaterThan(failedReads));
    const transcript = await waitFor(() => document.querySelector("[data-chat-scroll-root]") as HTMLElement);
    expect(await within(transcript).findByText("Kept question")).toBeInTheDocument();
  });

  /** A tutor thread that was started from message 7 of conversation s1. */
  const forkThread = (): SessionSummary => ({
    id: "thread-1",
    session_id: "thread-1",
    title: "Why fork returns twice",
    created_at: 1,
    updated_at: 1,
    message_count: 2,
    last_message: "",
    preferences: {
      parent_session_id: "s1",
      session_kind: "selection_tutor",
      tutor_source_message_id: 7,
    },
  });

  /** Open the tutor thread of message 7 in the side panel. */
  async function openThreadTab() {
    fireEvent.click(await screen.findByRole("button", { name: "Tutor threads on this message" }));
    fireEvent.click(
      await screen.findByRole("button", { name: "Open tutor thread: Why fork returns twice" }),
    );
    await screen.findByText("About this conversation");
    await settle();
  }

  /** Send from the open side chat and read which message the turn files the thread under. */
  async function sideChatAnchor() {
    const before = commands("start_turn").length;
    // The side chat's own box: the nearest one around its pinned card.
    const box = await waitFor(() => {
      let pane: HTMLElement | null = screen.getByText("About this conversation");
      while (pane && !within(pane).queryByRole("textbox")) pane = pane.parentElement;
      return within(pane!).getByRole("textbox");
    });
    await settle();
    await act(async () => {
      replaceComposerText(box, "Why twice?");
      fireEvent.keyDown(box, { key: "Enter" });
    });
    await waitFor(() => expect(commands("start_turn").length).toBe(before + 1));
    const context = commands("start_turn").at(-1)!.selection_tutor_context as Json | undefined;
    return context?.quoted_message_id;
  }

  it("clears an open side chat when its thread is detached from a message", async () => {
    server.threads = [forkThread()];
    saveSession("thread-1");
    saveSession("s1", [saved(7, "user", "Explain photosynthesis")]);
    await openChat("s1");
    await openThreadTab();

    fireEvent.click(await screen.findByRole("button", { name: "Tutor threads on this message" }));
    const detach = await screen.findByRole("button", { name: "Detach from this message" });
    await act(async () => {
      fireEvent.click(detach);
    });

    const patchCall = recorded.find(
      (call) => call.pathname === "/api/sessions/thread-1/organization" && call.method === "PATCH",
    );
    expect(patchCall!.json()).toEqual({ tutor_source_message_id: null });
    // The tab must forget the anchor too, or its next send would file the
    // thread back under the message the learner just detached.
    expect(await sideChatAnchor()).toBeNull();
  });

  it("clears deleted-source tabs after deleting a turn", async () => {
    server.threads = [forkThread()];
    saveSession("thread-1");
    saveSession("s1", [
      saved(7, "user", "Explain photosynthesis"),
      saved(8, "assistant", "Plants convert sunlight.", 7),
    ]);
    await openChat("s1");
    await openThreadTab();
    server.deleted = { detached_thread_ids: ["thread-1"], deleted_message_ids: [7, 8] };
    saveSession("s1", []);

    const transcript = document.querySelector("[data-chat-scroll-root]") as HTMLElement;
    fireEvent.click(await within(transcript).findByRole("button", { name: "Delete" }));
    await act(async () => {
      fireEvent.click(within(transcript).getByRole("button", { name: "Delete" }));
    });
    await settle();

    expect(
      recorded.some((call) => call.pathname === "/api/sessions/s1/messages/7" && call.method === "DELETE"),
    ).toBe(true);
    // The open tab forgets the deleted message's anchor.
    expect(await sideChatAnchor()).toBeNull();
  });

});
