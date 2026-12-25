// MIT-licensed project file (not derived from DeepTutor sources).
// The student goes on in an older version while another is being answered: the real page, composer,
// chat state and turn client over a stand-in for the network.
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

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

beforeEach(() => {
  seq = 0;
  vi.mocked(notify).mockClear();
  Socket.all = [];
  localStorage.clear();
  sessionStorage.clear();
  updateRecoveryPrincipal({ enabled: false, authenticated: true });
  vi.stubGlobal("fetch", async (input: RequestInfo | URL) =>
    String(input).endsWith("/api/sessions/s1")
      ? Response.json({ id: "s1", session_id: "s1", title: "", messages: [
        { id: 1, session_id: "s1", role: "user", content: "Why?", events: [] },
        { id: 2, session_id: "s1", role: "assistant", content: "So.", events: [],
          parent_message_id: 1 },
      ] })
      : Response.json({ enabled: false, authenticated: true }));
  vi.stubGlobal("WebSocket", Socket);
});
afterEach(() => vi.unstubAllGlobals());

const confirmStop = () => receive({
  protocol_version: "8.0", type: "command_ack", command_type: "cancel_turn",
  command_id: commands("cancel_turn")[0].command_id, accepted: true,
  session_id: "s1", turn_id: "t2", metadata: {},
});
const stopped = () => receive({
  protocol_version: "8.0", type: "done", source: "chat", stage: "", content: "",
  metadata: { status: "cancelled", user_message_id: 3, assistant_message_id: 4 },
  session_id: "s1", turn_id: "t2", seq: 2, timestamp: 2,
});

/** The first question has been reworded, and the page shows its first wording again. */
async function backInOldVersion() {
  render(
    <ChatStateAdapterProvider>
      <ChatWorkspace />
    </ChatStateAdapterProvider>,
  );
  const input = await waitForComposerEditor();
  const write = async (text: string) => {
    await act(async () => replaceComposerText(input, text));
    fireEvent.keyDown(input, { key: "Enter" });
  };
  await write("Why?");
  await waitFor(() => expect(commands("start_turn")).toHaveLength(1));
  await streamed("session", { session_id: "s1", turn_id: "t1" });
  await streamed("content", {}, "So.");
  await streamed("done", { status: "completed", user_message_id: 1, assistant_message_id: 2 });
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByDisplayValue("Why?"), { target: { value: "Why really?" } });
  fireEvent.keyDown(screen.getByDisplayValue("Why really?"), { key: "Enter" });
  await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
  await receive({
    protocol_version: "8.0", type: "session", source: "chat", stage: "", content: "",
    metadata: { session_id: "s1", turn_id: "t2" }, session_id: "s1", turn_id: "t2", seq: 1,
    timestamp: 1,
  });
  fireEvent.click(await screen.findByRole("button", { name: /previous/i }));
  await screen.findByText("So.");
  return { input: await waitForComposerEditor(), write };
}
const stopping = "The other version is being stopped. Your message is sent after that.";

it("keeps the words in the box until the other version has stopped, then sends them", async () => {
  const { input, write } = await backInOldVersion();
  await write("Go on");
  await screen.findByText(stopping);
  expect(composerText(input)).toBe("Go on");
  expect(commands("cancel_turn")).toMatchObject([{ turn_id: "t2" }]);

  await confirmStop();
  expect(commands("start_turn")).toHaveLength(2);
  await stopped();
  await waitFor(() => expect(commands("start_turn")).toHaveLength(3));
  expect(commands("start_turn")[2]).toMatchObject({ content: "Go on", parent_message_id: 2 });
  expect(composerText(input)).toBe("");
  expect(screen.queryByText(stopping)).toBeNull();
  expect(notify).not.toHaveBeenCalled();
});

it("does not send what the student has taken back meanwhile", async () => {
  const { input, write } = await backInOldVersion();
  await write("Go on");
  await screen.findByText(stopping);
  await new Promise((resolve) => setTimeout(resolve, 600));
  fireEvent.click(screen.getByText("Don't send yet", { selector: "[role=status] button" }));
  await confirmStop();
  await stopped();
  expect(composerText(input)).toBe("Go on");
  expect(commands("start_turn")).toHaveLength(2);
});
