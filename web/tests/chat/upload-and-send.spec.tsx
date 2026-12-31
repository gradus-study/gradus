// MIT-licensed project file (not derived from DeepTutor sources).
// A file from the picker to the admitted message, and an answer that came too late: the real page,
// composer, chat state and turn client over a stand-in for the network.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { ChatStateAdapterProvider, useChatStateAdapter } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/core/client-cache";
import { subscribeNotifications, type Notification } from "@/lib/notifications";
import { updateRecoveryPrincipal } from "@/core/account/recovery-principal";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
} from "@/tests/helpers/boundary";
import {
  composerText,
  replaceComposerText,
  waitForComposerEditor,
} from "../helpers/composer-editor";

initI18n("en");

const NOW = Date.UTC(2099, 0, 2, 3, 4, 5);
vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));

const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");

type Json = Record<string, unknown>;

class Socket extends EventTarget {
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
    this.commands.push(JSON.parse(raw));
  }
  close() {
    this.readyState = 3;
  }
}
class Request {
  static all: Request[] = [];
  upload: { onprogress?: (event: { loaded: number }) => void } = {};
  onload?: () => void;
  onloadend?: () => void;
  status = 0;
  response: unknown = null;
  open(_method: string, url: string) {
    if (url.includes("/files/uploads")) Request.all.push(this);
  }
  setRequestHeader() {}
  send() {}
  abort() {}
}
/** The browser's image decoder: the page's own copy of a small photo opens at once; one from the
 *  server arrives when a test says so. */
class Picture {
  static all: Picture[] = [];
  onload?: () => void;
  onerror?: () => void;
  naturalWidth = 64;
  naturalHeight = 48;
  #src = "";
  constructor() {
    Picture.all.push(this);
  }
  get src() {
    return this.#src;
  }
  set src(url: string) {
    this.#src = url;
    if (url.startsWith("blob:")) queueMicrotask(() => this.onload?.());
  }
}

const commands = (type: string) =>
  Socket.all.flatMap((socket) => socket.commands).filter((command) => command.type === type);
let seq = 0;
const receive = (message: Json) =>
  act(async () => {
    Socket.all
      .at(-1)!
      .dispatchEvent(new MessageEvent("message", { data: JSON.stringify(message) }));
  });
const streamed = (type: string, metadata: Json, content = "") =>
  receive({
    protocol_version: "9.0", type, source: "chat", stage: "", content, metadata,
    session_id: "s1", turn_id: "t1", seq: ++seq, timestamp: seq,
  });
const uploaded = (id: string) =>
  act(async () => {
    const request = Request.all.at(-1)!;
    request.status = 201;
    request.response = {
      upload_id: id, filename: "photo.png", mime_type: "image/png", size_bytes: 1,
      expires_at: NOW / 1000 + 3600,
    };
    request.onload?.();
    request.onloadend?.();
  });

let chat: ReturnType<typeof useChatStateAdapter>;
/** The page's own chat state, for what the page does without the composer. */
function ChatState() {
  const current = useChatStateAdapter();
  useLayoutEffect(() => {
    chat = current;
  });
  return null;
}

async function openPage() {
  const { container } = render(
    <AppShellTestProvider>
      <ChatStateAdapterProvider>
        <ChatState />
        <ChatWorkspace />
      </ChatStateAdapterProvider>
    </AppShellTestProvider>,
  );
  const input = await waitForComposerEditor();
  const choose = async () => {
    const picker = container.querySelector<HTMLInputElement>("input[type=file]")!;
    fireEvent.change(picker, {
      target: { files: [new File(["x"], "photo.png", { type: "image/png" })] },
    });
    await waitFor(() => expect(Request.all).toHaveLength(1));
  };
  const write = async (text: string) => {
    await act(async () => replaceComposerText(input, text));
    fireEvent.keyDown(input, { key: "Enter" });
  };
  return { container, input, choose, write };
}

let notifications: Notification[] = [];
let unsubscribeNotifications: (() => void) | undefined;

beforeEach(() => {
  seq = 0;
  notifications = [];
  unsubscribeNotifications = subscribeNotifications((n) => notifications.push(n));
  Socket.all = [];
  Request.all = [];
  Picture.all = [];
  invalidateClientCache("");
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState(null, "", "/chat");
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  stubFetch((request) => {
    if (request.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    if (request.pathname === "/api/knowledge-bases/list") {
      return jsonResponse([]);
    }
    if (request.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: false, authenticated: true });
    }
    return undefined;
  });
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("XMLHttpRequest", Request);
  vi.stubGlobal("Image", Picture);
  let made = 0;
  URL.createObjectURL = () => `blob:photo-${++made}`;
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => {
  unsubscribeNotifications?.();
  vi.unstubAllGlobals();
});

const uploading = "Files are uploading. The message is sent when they are done.";

it("uploads a chosen picture, sends it with the message and shows it from the server", async () => {
  const { container, input, choose, write } = await openPage();
  await choose();
  await write("What is this?");
  await screen.findByText(uploading);
  expect(commands("start_turn")).toEqual([]);

  await uploaded("u1");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
  expect(commands("start_turn")[0]).toMatchObject({
    content: "What is this?",
    attachments: [{ type: "upload", upload_id: "u1" }],
  });
  expect(composerText(input)).toBe("");
  const picture = () => container.querySelector<HTMLImageElement>("img[src*='photo']");
  await waitFor(() => expect(picture()?.getAttribute("src")).toMatch(/^blob:photo-/));
  const local = picture()!.getAttribute("src")!;

  await streamed("session", { session_id: "s1", turn_id: "t1" });
  expect(URL.revokeObjectURL).not.toHaveBeenCalledWith(local);
  await act(async () => Picture.all.at(-1)!.onload?.());
  expect(picture()?.getAttribute("src")).toMatch(/\/files\/attachments\/s1\/u1\/photo\.png/);
  expect(vi.mocked(URL.revokeObjectURL).mock.calls.filter(([url]) => url === local)).toHaveLength(1);
});

/** The tutor asks, a file is chosen, and the answer waits for the server's word on it. */
async function answerWithFile() {
  const { input, choose, write } = await openPage();
  await write("Teach me");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
  await streamed("session", { session_id: "s1", turn_id: "t1" });
  await streamed("tool_call", {
    call_id: "ask", tool_call_id: "ask", tool_name: "ask_user", args: {},
  }, "ask_user");
  await streamed("tool_result", {
    call_id: "ask", tool_call_id: "ask", tool: "ask_user", tool_name: "ask_user", success: true,
    ask_user: true,
    tool_metadata: { ask_user: { questions: [{ id: "q", prompt: "Which one?" }] } },
  }, "asked");
  await choose();
  await write("the second");
  await waitFor(() => expect(commands("submit_user_reply")).toHaveLength(1));
  const refuse = () => receive({
    protocol_version: "9.0", type: "command_ack", command_type: "submit_user_reply",
    command_id: commands("submit_user_reply")[0].command_id, accepted: false,
    error_code: "not_waiting", session_id: "s1", turn_id: "t1", metadata: {},
  });
  return { input, refuse };
}

it("sends a refused answer as a message only once its file has arrived", async () => {
  const { input, refuse } = await answerWithFile();
  await refuse();
  await screen.findByText(uploading);
  expect(composerText(input)).toBe("the second");
  expect(commands("start_turn")).toHaveLength(1);
  await streamed("done", { status: "completed", user_message_id: 1, assistant_message_id: 2 });

  await uploaded("u2");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
  expect(commands("start_turn")[1]).toMatchObject({
    content: "the second",
    attachments: [{ type: "upload", upload_id: "u2" }],
  });
});

it.each([
  ["its file failed", "the second"],
  ["something else is being written", "the second\nand another"],
])("says that a refused answer is back in the box when %s", async (reason, text) => {
  const { input, refuse } = await answerWithFile();
  await act(async () => {
    if (reason !== "its file failed") return replaceComposerText(input, "and another");
    const request = Request.all.at(-1)!;
    request.status = 500;
    request.onload?.();
    request.onloadend?.();
  });
  await refuse();
  await waitFor(() => expect(composerText(input)).toBe(text));
  expect(notifications).toEqual([
    expect.objectContaining({
      message: "This question has ended, so your answer was not sent. You can carry on in the box below.",
      tone: "error",
    }),
  ]);
  expect(commands("start_turn")).toHaveLength(1);
});

it("puts a waiting message back without naming a size when its old-style file cannot be uploaded", async () => {
  const { input, write } = await openPage();
  await write("First");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
  await streamed("session", { session_id: "s1", turn_id: "t1" });
  // A message kept by an older page holds its picture inline; it waits for the answer to end.
  await act(async () => {
    chat.queueMessage("Look", ["Look", [{
      type: "file", filename: "old.png", mime_type: "image/png", base64: "AA==",
    }]], false);
  });
  await streamed("done", {
    status: "completed", user_message_id: 1, assistant_message_id: 2, parent_message_id: null,
  });
  await waitFor(() => expect(Request.all).toHaveLength(1));
  await act(async () => {
    const request = Request.all[0];
    request.status = 500;
    request.onload?.();
    request.onloadend?.();
  });
  await waitFor(() => expect(composerText(input)).toBe("Look"));
  expect(screen.queryByText(/the files of one message can be at most/)).toBeNull();
});

it.each([
  [
    "their size", "attachment_size_exceeded", "The new files of one message can be 200 MB together.",
    [], /the files of one message can be at most/,
  ],
  [
    "a file that is gone", "attachment_unavailable",
    "These files can no longer be used. Please add them again.",
    [{ type: "upload", upload_id: "u1" }], /no longer available.*photo\.png/,
  ],
])("puts a message back in the box and names why when the server refuses %s", async (
  _why, reason, said, refused, notice,
) => {
  const { input, choose, write } = await openPage();
  await choose();
  await uploaded("u1");
  await write("Look");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
  // The server refuses the start as its protocol says, naming the files it could not take.
  await receive({
    protocol_version: "9.0", type: "protocol_error", error_code: reason,
    message: said, retryable: true, session_id: "", turn_id: "",
    metadata: { attachments: refused },
  });
  await waitFor(() => expect(composerText(input)).toBe("Look"));
  expect(await screen.findByText(notice)).toBeInTheDocument();
  // Only the reason that applies is given.
  const other = reason === "attachment_size_exceeded" ? /no longer available/ : /can be at most/;
  expect(screen.queryByText(other)).toBeNull();
});
