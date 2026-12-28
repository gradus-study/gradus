// MIT-licensed project file (not derived from DeepTutor sources).
// The chat page as the app mounts it: the real workspace, chat state, turn client and side panel,
// over a stand-in server. A test file replaces `next/navigation` and `next/dynamic` with the
// boundaries in ./chat-page-route; everything else is the app's own code.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { expect, vi } from "vitest";

import type { SessionDetail, SessionMessage } from "@/core/turn/session-message";
import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { fetchAuthStatus, invalidateAuthStatusCache } from "@/lib/auth";
import { invalidateClientCache } from "@/core/client-cache";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import type { SessionSummary } from "@/lib/session-api";
import { invalidateEnabledOptionalToolsCache } from "@/lib/tools-settings";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";
import { installBrowserDatabase, waitForBrowserDatabase } from "@/tests/helpers/browser-database";
import { replaceComposerText, waitForComposerEditor } from "@/tests/helpers/composer-editor";
import { followHistory } from "./chat-page-route";

initI18n("en");

const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");

export type Json = Record<string, unknown>;
export type Chat = ReturnType<typeof useChatStateAdapter>;

/** The turn connection. Every command the page sends is kept; the server answers with `receive`. */
export class Socket extends EventTarget {
  static OPEN = 1;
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
    const command = JSON.parse(raw) as Json;
    this.commands.push(command);
    server.onCommand?.(command, this);
  }
  close() {
    this.readyState = 3;
  }
  receive(message: Json) {
    this.dispatchEvent(
      new MessageEvent("message", {
        data: JSON.stringify({ protocol_version: "8.0", ...message }),
      }),
    );
  }
}

const MIME_TYPES: Record<string, string> = {
  pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg",
};
const mimeOf = (filename: string) =>
  MIME_TYPES[filename.split(".").at(-1)!.toLowerCase()] ?? "application/octet-stream";

/** What POST /files/uploads answers for a file. */
export const uploaded = (filename: string, mime_type = mimeOf(filename)) => ({
  upload_id: `u-${filename}`, filename, mime_type, size_bytes: 1,
  expires_at: Date.now() / 1000 + 3600,
});

/** An upload of the page. It finishes at once unless `server.upload` holds it. */
export class UploadRequest {
  upload: { onprogress?: (event: { loaded: number }) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  onloadend?: () => void;
  status = 0;
  response: unknown = null;
  filename = "";
  aborted = false;
  /** Anything but the upload endpoint is refused, as the server would. */
  refused = false;
  open(method: string, url: string) {
    const target = new URL(url, "http://localhost");
    this.refused = method !== "POST" || target.pathname !== "/files/uploads";
    this.filename = target.searchParams.get("filename") ?? "file";
  }
  setRequestHeader() {}
  send() {
    const work = this.refused
      ? Promise.reject(new Error("Not found"))
      : server.upload?.(this.filename) ?? Promise.resolve(uploaded(this.filename));
    void work.then(
      (payload) => {
        if (this.aborted) return;
        this.status = 201;
        this.response = payload;
        this.onload?.();
        this.onloadend?.();
      },
      () => {
        if (this.aborted) return;
        this.status = 500;
        this.onerror?.();
        this.onloadend?.();
      },
    );
  }
  abort() {
    this.aborted = true;
    this.onabort?.();
    this.onloadend?.();
  }
}

export const calcCourse = {
  course_id: "c_calc",
  discipline: "math",
  discipline_sub: "",
  canonical_name: "Calculus",
  aliases: [],
  path_id: "p_calc",
  path_status: "final",
  kind: "multi_book",
  books: [],
  status: "active",
  origin: "user_create",
  revision: 1,
  created_at: 0,
  updated_at: 0,
  outline_prompted_at: null,
};

type Answer = Response | Promise<Response>;

/** What the stand-in server holds and how it answers. Reset before every test. */
export const server = {
  /** The account signed in. */
  user: "learner-1",
  /** Until then the server cannot say who is signed in. */
  authKnown: Promise.resolve(),
  /** Holds an upload until the promise settles. */
  upload: undefined as ((filename: string) => Promise<Json>) | undefined,
  /** Saved conversations, as GET /api/sessions/{id} answers them. */
  sessions: new Map<string, SessionDetail>(),
  /** Reading a conversation waits for this; a rejection fails the read. */
  read: (_id: string): Promise<void> => Promise.resolve(),
  threads: [] as SessionSummary[],
  courses: false,
  /** The capabilities registered on the server. */
  capabilities: ["chat"],
  knowledgeList: (): Answer => jsonResponse([]),
  knowledgeCheck: (ref: string): Answer => jsonResponse({ name: ref }),
  tools: (): Answer => jsonResponse({ enabled_optional_tools: [], tools: [] }),
  /** What deleting a message answers. */
  deleted: { detached_thread_ids: [] as string[], deleted_message_ids: [] as number[] },
  /** Answers a command over the turn connection. */
  onCommand: undefined as ((command: Json, socket: Socket) => void) | undefined,
};

export let recorded: RecordedFetch[] = [];

/** A saved message row. */
export const saved = (
  id: number,
  role: "user" | "assistant",
  content: string,
  parent: number | null = null,
  more: Partial<SessionMessage> = {},
): SessionMessage => ({
  id, session_id: "", role, content, events: [], attachments: [], created_at: id,
  parent_message_id: parent, ...more,
});

/** A turn the server is still running, as a conversation lists it. */
export const runningTurn = (turn: string, session: string, capability = "chat") => ({
  id: turn, turn_id: turn, session_id: session, capability, status: "running" as const,
  error: "", created_at: 1, updated_at: 1, last_seq: 0,
});

/** Save a conversation on the stand-in server. */
export function saveSession(id: string, messages: SessionMessage[] = [], more: Partial<SessionDetail> = {}) {
  server.sessions.set(id, {
    id, session_id: id, title: "", created_at: 1, updated_at: Date.now() / 1000, status: "idle",
    preferences: {}, active_turns: [],
    ...more,
    messages: messages.map((message) => ({ ...message, session_id: id })),
  });
}

function answer(request: RecordedFetch): Answer | undefined {
  const { pathname, method } = request;
  if (pathname === "/api/auth/status") {
    return server.authKnown.then(() =>
      jsonResponse({ enabled: true, authenticated: true, user_id: server.user }));
  }
  if (pathname.startsWith("/files/uploads/")) return jsonResponse({ exists: true });
  if (pathname === "/api/capabilities/registered") {
    return jsonResponse({
      capabilities: server.capabilities.map((id) => ({ id, available: true })),
    });
  }
  if (pathname === "/api/settings/workspace/registrations") return jsonResponse({ workspaces: [] });
  if (pathname === "/api/settings/workspace/resources") {
    return jsonResponse({ skills: [], mcp: [], knowledge_bases: [] });
  }
  if (pathname === "/api/settings/llm-options") return jsonResponse({ options: [], active: null });
  if (pathname === "/api/subagents/settings") return jsonResponse({ consult_budget: 3, backends: {} });
  if (pathname === "/api/subagents/connections") return jsonResponse({ connections: [] });
  if (pathname === "/api/knowledge-bases/list") return server.knowledgeList();
  if (
    pathname.startsWith("/api/knowledge-bases/") &&
    pathname !== "/api/knowledge-bases/supported-file-types"
  ) {
    return server.knowledgeCheck(decodeURIComponent(pathname.slice("/api/knowledge-bases/".length)));
  }
  if (pathname === "/api/tools") return server.tools();
  if (pathname === "/api/courses") {
    return jsonResponse({ courses: server.courses ? [calcCourse] : [] });
  }
  if (/^\/api\/courses\/sessions\/[^/]+\/unbind$/.test(pathname) && method === "POST") {
    return jsonResponse({ unbound: true, previous_course_id: "c_calc", binding: null });
  }
  const courseSession = /^\/api\/courses\/sessions\/([^/]+)$/.exec(pathname);
  if (courseSession && method === "GET") {
    const id = decodeURIComponent(courseSession[1]);
    return jsonResponse(
      server.courses
        ? {
            binding: {
              binding_id: "b1", session_id: id, course_id: "c_calc", state: "bound",
              source: "jev_auto", confirmed: true, origin_turn_id: "t1", created_at: 0,
              resolved_at: 0, ended_at: null,
            },
            course: calcCourse,
            proposals: [],
          }
        : { binding: null, course: null, proposals: [] },
    );
  }
  if (pathname === "/api/sessions/capabilities") return jsonResponse({ submission_replacement: true });
  if (pathname === "/api/sessions" && method === "GET") {
    return jsonResponse({
      sessions: [...server.sessions.values()].map((detail) => ({
        id: detail.id, session_id: detail.session_id, title: detail.title,
        created_at: detail.created_at, updated_at: detail.updated_at,
        message_count: detail.messages.length, last_message: "",
      })),
    });
  }
  if (/^\/api\/sessions\/[^/]+\/threads$/.test(pathname)) {
    return jsonResponse({ threads: server.threads });
  }
  const organization = /^\/api\/sessions\/([^/]+)\/organization$/.exec(pathname);
  if (organization) {
    const id = decodeURIComponent(organization[1]);
    return jsonResponse({ session: { session_id: id, title: "", preferences: {} } });
  }
  if (/^\/api\/sessions\/[^/]+\/messages\/\d+$/.test(pathname) && method === "DELETE") {
    return jsonResponse({ deleted: true, ...server.deleted });
  }
  const branches = /^\/api\/sessions\/([^/]+)\/branch-selection$/.exec(pathname);
  if (branches && method === "PUT") {
    const { selected_branches } = request.json() as { selected_branches: Record<string, number> };
    const detail = server.sessions.get(decodeURIComponent(branches[1]));
    if (detail) detail.preferences = { ...detail.preferences, selected_branches };
    return jsonResponse({ selected_branches });
  }
  const session = /^\/api\/sessions\/([^/]+)$/.exec(pathname);
  if (session && method === "GET") {
    const id = decodeURIComponent(session[1]);
    return server.read(id).then(() => {
      const detail = server.sessions.get(id);
      return detail ? jsonResponse(detail) : jsonResponse({ detail: "Not found" }, 404);
    });
  }
  return undefined;
}

export function setupChatPage() {
  invalidateAuthStatusCache();
  invalidateClientCache("");
  invalidateEnabledOptionalToolsCache();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/chat");
  stopFollowingHistory = followHistory();
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "learner-1" });
  Socket.all = [];
  sequences = new Map();
  server.user = "learner-1";
  server.authKnown = Promise.resolve();
  server.upload = undefined;
  server.sessions = new Map();
  server.read = () => Promise.resolve();
  server.threads = [];
  server.courses = false;
  server.capabilities = ["chat"];
  server.knowledgeList = () => jsonResponse([]);
  server.knowledgeCheck = (ref) => jsonResponse({ name: ref });
  server.tools = () => jsonResponse({ enabled_optional_tools: [], tools: [] });
  server.deleted = { detached_thread_ids: [], deleted_message_ids: [] };
  server.onCommand = undefined;
  installBrowserDatabase();
  // jsdom lays nothing out, so it cannot scroll an element into view.
  Element.prototype.scrollIntoView ??= () => undefined;
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("XMLHttpRequest", UploadRequest);
  URL.createObjectURL ??= () => "blob:test";
  URL.revokeObjectURL ??= () => undefined;
  recorded = stubFetch((request) => answer(request)).calls;
}

let stopFollowingHistory = () => {};

export async function cleanupChatPage() {
  // The page goes first: it would otherwise follow what is reset below.
  cleanup();
  await act(async () => {
    await vi.dynamicImportSettled();
    await waitForBrowserDatabase();
  });
  stopFollowingHistory();
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/");
}

export let chat: Chat;
/** The page's own chat state, to read what it holds. */
function ChatProbe() {
  const current = useChatStateAdapter();
  useLayoutEffect(() => {
    chat = current;
  });
  return null;
}

export const shell = { setActiveSessionId: vi.fn() };

/** What the app shell gives the chat layout. */
export function ChatProviders({ children }: { children: React.ReactNode }) {
  return (
    <AppShellTestProvider value={{ setActiveSessionId: shell.setActiveSessionId, language: "en" }}>
      <ChatStateAdapterProvider>
        <ChatProbe />
        {children}
      </ChatStateAdapterProvider>
    </AppShellTestProvider>
  );
}

export function ChatPage() {
  return (
    <ChatProviders>
      <ChatWorkspace />
    </ChatProviders>
  );
}

/** Let what the page asked for arrive and be drawn. */
export const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

/** Open the page at `/chat` or at a saved conversation, with a query, and wait for its composer. */
export async function openChat(sessionId?: string, search = "") {
  shell.setActiveSessionId = vi.fn();
  window.history.replaceState(null, "", `${sessionId ? `/chat/${sessionId}` : "/chat"}${search}`);
  const view = render(<ChatPage />);
  await waitForComposerEditor();
  // SessionViewerPanel uses the same cached request after it loads; settle it under act first.
  await act(async () => {
    await fetchAuthStatus();
  });
  await settle();
  return view;
}

/** Go to another address of the chat page, as a link in the sidebar does. */
export async function goTo(sessionId: string | null) {
  await act(async () =>
    window.history.pushState(null, "", sessionId ? `/chat/${sessionId}` : "/chat"));
  await settle();
}

export async function sendFromComposer(content = "Explain photosynthesis") {
  const textbox = screen.getByRole("textbox");
  await act(async () => replaceComposerText(textbox, content));
  await act(async () => {
    fireEvent.keyDown(textbox, { key: "Enter" });
  });
  await settle();
}

export const commands = (type: string) =>
  Socket.all.flatMap((socket) => socket.commands).filter((command) => command.type === type);

/** How many events each turn has sent: a turn numbers its own from 1. */
let sequences = new Map<string, number>();
/** The connection the page last sent a command on: the one a turn's events come back over. */
export const lastUsedSocket = () =>
  Socket.all.findLast((socket) => socket.commands.length > 0) ?? Socket.all.at(-1)!;

/** One event of `turn` from the server, on the connection the page last sent a command on. */
export const streamed = (turn: string, type: string, metadata: Json = {}, content = "", session = "s1") =>
  act(async () => {
    const seq = (sequences.get(turn) ?? 0) + 1;
    sequences.set(turn, seq);
    lastUsedSocket().receive({
      type, source: "chat", stage: "responding", content, metadata,
      session_id: session, turn_id: turn, seq, timestamp: seq,
    });
  });

/** The server takes the last question on as `turn` of conversation `session`. */
export async function admit(turn: string, session = "s1") {
  await waitFor(() => expect(commands("start_turn").length).toBeGreaterThan(0));
  await streamed(turn, "session", { session_id: session, turn_id: turn }, "", session);
}

/** The tutor asks the student a question and waits. */
export const askUser = (turn: string, session = "s1") =>
  streamed(turn, "tool_result", {
    tool_call_id: "call-1",
    tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which one?" }] } },
  }, "", session);

/** The page's own composer, and the space below it that keeps it in the middle of an empty page. */
export const mainComposer = () => document.querySelector<HTMLElement>("[data-main-composer]")!;
export const composerSpacer = () => document.querySelector<HTMLElement>("[data-composer-spacer]")!;
/** The composer stays at the bottom, where a conversation keeps it, while one is being opened. */
export const isComposerPinned = () => composerSpacer().style.flexGrow === "0";

export const attachmentNames = () =>
  screen
    .queryAllByRole("button", { name: /^Remove / })
    .map((button) => button.getAttribute("aria-label")!.replace(/^Remove /, ""));

export const pasteFiles = (...names: string[]) => {
  const textbox = screen.getByRole("textbox");
  const event = new Event("paste", { bubbles: true, cancelable: true });
  Object.defineProperty(event, "clipboardData", {
    value: {
      items: names.map((name) => ({
        kind: "file",
        getAsFile: () => new File(["x"], name, { type: "image/jpeg" }),
      })),
    },
  });
  fireEvent(textbox, event);
};
