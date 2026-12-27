// Modified by the Gradus project, 2026.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import SessionViewerPanel, {
  type SessionViewerPanelHandle,
  type SessionViewerPanelProps,
} from "@/components/chat/home/SessionViewerPanel";
import { QuizFollowupProvider } from "@/context/QuizFollowupContext";
import { initI18n } from "@/i18n/init";
import { buildSessionActivity } from "@/lib/session-activity";
import type { SessionSummary } from "@/lib/session-api";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";
import { installBrowserDatabase } from "@/tests/helpers/browser-database";
import { replaceComposerText } from "@/tests/helpers/composer-editor";

// The side chat's real composer sends the turn; what the anchor decides is the
// quoted_message_id that turn carries over the connection.
type Json = Record<string, unknown>;

class Socket extends EventTarget {
  static all: Socket[] = [];
  readyState = 0;
  commands: Json[] = [];
  constructor() {
    super();
    Socket.all.push(this);
    queueMicrotask(() => {
      this.readyState = 1;
      this.dispatchEvent(new Event("open"));
    });
  }
  send(raw: string) {
    this.commands.push(JSON.parse(raw));
  }
  close() {
    this.readyState = 3;
  }
  receive(message: Json) {
    this.dispatchEvent(
      new MessageEvent("message", { data: JSON.stringify({ protocol_version: "8.0", ...message }) }),
    );
  }
}

const api = vi.hoisted(() => ({
  listSessionThreads: vi.fn(async () => [] as unknown[]),
  getSession: vi.fn(async () => ({ messages: [] as unknown[] })),
}));
vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listSessionThreads: api.listSessionThreads,
  getSession: api.getSession,
}));

initI18n("en");

beforeEach(() => {
  Socket.all = [];
  vi.stubGlobal("WebSocket", Socket);
  installBrowserDatabase();
  stubFetch((request) => {
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: true, authenticated: true, user_id: "learner-1" });
    }
    return undefined;
  });
});

afterEach(async () => {
  await settled();
  cleanup();
  vi.unstubAllGlobals();
  api.listSessionThreads.mockReset().mockResolvedValue([]);
  api.getSession.mockReset().mockResolvedValue({ messages: [] });
});

/** Let the composer finish loading what it asks for on mount, and a send reach the socket. */
const settled = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const started = () =>
  Socket.all.flatMap((socket) =>
    socket.commands.filter((command) => command.type === "start_turn").map((command) => ({ socket, command })),
  );

/** Send from the open side chat and read which message the turn files the thread under. */
async function sendAndReadAnchor(text = "Why twice?") {
  const before = started().length;
  const tab = await screen.findByText("About this conversation");
  const pane = tab.closest("[data-session-viewer-tab-panel]") ?? document.body;
  const box = await waitFor(() => within(pane as HTMLElement).getByRole("textbox"));
  await settled();
  replaceComposerText(box, text);
  await act(async () => {
    fireEvent.keyDown(box, { key: "Enter" });
  });
  await waitFor(() => expect(started().length).toBe(before + 1));
  const { command } = started().at(-1)!;
  const context = command.selection_tutor_context as Json | undefined;
  return context?.quoted_message_id;
}

const conversation = { title: "Fork and exec", leafMessageId: 12, language: "en" };
const ada = { kind: "subagent" as const, id: "ada", name: "Ada" };

function renderPanel() {
  const ref = createRef<SessionViewerPanelHandle>();
  const props: SessionViewerPanelProps = {
    open: true,
    sessionId: "session-a",
    sessionKey: "session-a",
    conversation,
    activity: buildSessionActivity([]),
    onClose: () => {},
    onAutoOpen: () => {},
  };
  render(
    <QuizFollowupProvider>
      <SessionViewerPanel ref={ref} {...props} />
    </QuizFollowupProvider>,
  );
  return ref;
}

function threadRow(sourceMessageId: number | string | null): SessionSummary {
  return {
    id: "thread-1",
    session_id: "thread-1",
    title: "Why fork returns twice",
    created_at: 1,
    updated_at: 1_700_000_000,
    message_count: 0,
    last_message: "",
    preferences: {
      parent_session_id: "session-a",
      session_kind: "selection_tutor",
      answer_by: "subagent:ada",
      tutor_source_message_id: sourceMessageId,
    },
  };
}

it("files the first send under the message the passage came from", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatTab({ responder: ada, quote: "rc = fork()", sourceMessageId: 7 }));

  expect(await sendAndReadAnchor()).toBe(7);
});

it("keeps the anchor when the side chat is opened again without a new selection", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatTab({ responder: ada, quote: "rc = fork()", sourceMessageId: 7 }));
  await screen.findByText("About this conversation");
  // Bare open: nothing new is being asked about, so the thread stays put.
  act(() => ref.current!.openSideChatTab({ responder: ada }));

  expect(await sendAndReadAnchor()).toBe(7);
});

it("leaves the thread unattached when a new selection has no persisted message", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatTab({ responder: ada, quote: "rc = fork()", sourceMessageId: 7 }));
  await screen.findByText("About this conversation");
  // The passage comes from an optimistic row: its negative temporary id is
  // not a message the thread can be filed under, so the old anchor must go.
  act(() => ref.current!.openSideChatTab({ responder: ada, quote: "A draft passage", sourceMessageId: null }));

  expect(await sendAndReadAnchor()).toBeNull();
});

it("forgets an open tab's anchor when its thread is detached", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatThread(threadRow(7)));
  await screen.findByText("About this conversation");
  act(() => ref.current!.clearSideChatSource("thread-1", 7));

  expect(await sendAndReadAnchor()).toBeNull();
});

it("keeps a detached thread's anchor when another message is detached", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatThread(threadRow(7)));
  await screen.findByText("About this conversation");
  act(() => ref.current!.clearSideChatSource("thread-1", 8));

  expect(await sendAndReadAnchor()).toBe(7);
});

it("forgets a new side chat's anchor once its first send binds a session", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatTab({ responder: ada, quote: "rc = fork()", sourceMessageId: 7 }));
  expect(await sendAndReadAnchor("First")).toBe(7);

  // The server names the new thread and finishes the turn: the tab still has
  // no followupSessionId — the bound session only lives in the thread state.
  const { socket } = started().at(-1)!;
  await act(async () => {
    socket.receive({ type: "session", source: "chat", stage: "", content: "", seq: 1, timestamp: 1,
      session_id: "thread-1", turn_id: "t1", metadata: { session_id: "thread-1", turn_id: "t1" } });
    socket.receive({ type: "done", source: "chat", stage: "", content: "", seq: 2, timestamp: 2,
      session_id: "thread-1", turn_id: "t1", metadata: { status: "completed" } });
  });

  act(() => ref.current!.clearSideChatSource("thread-1", 7));
  expect(await sendAndReadAnchor("Second")).toBeNull();
});

it("keeps an anchor the learner moved after the detached one", async () => {
  const ref = renderPanel();

  act(() => ref.current!.openSideChatThread(threadRow(7)));
  await screen.findByText("About this conversation");
  act(() => ref.current!.openSideChatTab({ responder: ada, quote: "execve()", sourceMessageId: 9 }));

  // The marker under message 7 was detached, but the tab already points at 9:
  // the newest selection wins over the entry point that was removed.
  act(() => ref.current!.clearSideChatSource("thread-1", 7));
  expect(await sendAndReadAnchor()).toBe(9);
});
