// MIT-licensed project file (not derived from DeepTutor sources).
// A file from the picker to the admitted message, and an answer that came too late: the real page,
// composer, chat state and turn client over a stand-in for the network.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type { TurnFlow } from "@/core/turn/turn-flow";
import { ChatStateAdapterProvider } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
import { notify } from "@/lib/notifications";
import { updateRecoveryPrincipal } from "@/lib/recovery-principal";
import {
  composerText,
  replaceComposerText,
  waitForComposerEditor,
} from "../helpers/composer-editor";

initI18n("en");

vi.mock("@/core/composer/photos", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/core/composer/photos")>()),
  preparePhoto: async (file: File) => file,
}));
vi.mock("@/features/chat/controllers/useChatRouteSession", () => {
  const router = { push: vi.fn(), replace: vi.fn() };
  return { useChatRouteSession: () => ({ sessionId: null, router }) };
});
vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => "/chat",
  useSearchParams: () => new URLSearchParams(),
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));
vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
}));
vi.mock("@/hooks/useChatWorkspaces", () => ({
  useChatWorkspaces: () => ({ workspaces: [], error: "" }),
}));
vi.mock("@/features/knowledge/api/catalog", () => ({ listKnowledgeBases: async () => [] }));
vi.mock("@/lib/notifications", () => ({ notify: vi.fn() }));
const page = vi.hoisted(() => ({ flow: null as unknown as TurnFlow }));
vi.mock("@/core/turn/turn-flow", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/core/turn/turn-flow")>();
  return {
    ...original,
    createTurnFlow: (options: Parameters<typeof original.createTurnFlow>[0]) =>
      (page.flow = original.createTurnFlow(options)),
  };
});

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
class Picture {
  static all: Picture[] = [];
  onload?: () => void;
  src = "";
  constructor() {
    Picture.all.push(this);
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
    protocol_version: "8.0", type, source: "chat", stage: "", content, metadata,
    session_id: "s1", turn_id: "t1", seq: ++seq, timestamp: seq,
  });
const uploaded = (id: string) =>
  act(async () => {
    const request = Request.all.at(-1)!;
    request.status = 201;
    request.response = {
      upload_id: id, filename: "photo.png", mime_type: "image/png", size_bytes: 1,
      expires_at: Date.now() / 1000 + 3600,
    };
    request.onload?.();
    request.onloadend?.();
  });

async function openPage() {
  const { container } = render(
    <ChatStateAdapterProvider>
      <ChatWorkspace />
    </ChatStateAdapterProvider>,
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

beforeEach(() => {
  seq = 0;
  vi.mocked(notify).mockClear();
  Socket.all = [];
  Request.all = [];
  Picture.all = [];
  localStorage.clear();
  sessionStorage.clear();
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  vi.stubGlobal("fetch", async () => Response.json({ enabled: false, authenticated: true }));
  vi.stubGlobal("WebSocket", Socket);
  vi.stubGlobal("XMLHttpRequest", Request);
  vi.stubGlobal("Image", Picture);
  URL.createObjectURL = () => "blob:photo";
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => vi.unstubAllGlobals());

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
  await waitFor(() => expect(picture()?.getAttribute("src")).toBe("blob:photo"));

  await streamed("session", { session_id: "s1", turn_id: "t1" });
  expect(URL.revokeObjectURL).not.toHaveBeenCalled();
  await act(async () => Picture.all.at(-1)!.onload?.());
  expect(picture()?.getAttribute("src")).toMatch(/\/files\/attachments\/s1\/u1\/photo\.png/);
  expect(URL.revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:photo");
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
    protocol_version: "8.0", type: "command_ack", command_type: "submit_user_reply",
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
  expect(notify).toHaveBeenCalledExactlyOnceWith(
    "This question has ended, so your answer was not sent. You can carry on in the box below.",
    { tone: "error" },
  );
  expect(commands("start_turn")).toHaveLength(1);
});

it.each([true, undefined])("names the size of the files only for a refusal (%s)", async (isRefused) => {
  const { input } = await openPage();
  await act(async () => page.flow.giveBack({
    sessionKey: page.flow.state.get().conversations.selectedKey!, content: "Look",
    attachments: [], missing: [], isRefused,
  }));
  await waitFor(() => expect(composerText(input)).toBe("Look"));
  const tooLarge = screen.queryByText(/the files of one message can be at most/);
  expect(tooLarge === null).toBe(!isRefused);
});
