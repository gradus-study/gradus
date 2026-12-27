// MIT-licensed project file (not derived from DeepTutor sources).
// What the student has not sent yet, in the real composer, while the page goes from one
// conversation to another.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useSyncExternalStore } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";
import { installBrowserDatabase } from "../helpers/browser-database";
import { composerText, replaceComposerText } from "../helpers/composer-editor";
import "@/app/(workspace)/chat/layout";

initI18n("en");

const server = vi.hoisted(() => ({
  photo: vi.fn(),
  user: "u1",
  /** Until then the stored drafts cannot be read. */
  known: Promise.resolve(),
  /** Optional custom upload resolver for tests that hold an upload open. */
  onUpload: null as ((filename: string) => Promise<Record<string, unknown>>) | null,
}));

vi.mock("@/core/composer/photos", async (original) => ({
  ...(await original<typeof import("@/core/composer/photos")>()),
  preparePhoto: server.photo,
}));
vi.mock("next/dynamic", () => ({ default: () => () => null }));

const page = vi.hoisted(() => ({
  route: null as string | null,
  state: {} as Record<string, unknown>,
  version: 0,
  listeners: new Set<() => void>(),
  adapter: {} as Record<string, unknown>,
  reply: async (): Promise<boolean> => true,
  load: async (): Promise<void> => undefined,
  sent: [] as string[],
}));
const usePage = () =>
  useSyncExternalStore(
    (listener) => (page.listeners.add(listener), () => page.listeners.delete(listener)),
    () => page.version,
  );
vi.mock("@/features/chat/ChatStateAdapter", () => ({
  useChatStateAdapter: () => (usePage(), { ...page.adapter, state: page.state }),
}));
vi.mock("next/navigation", async (original) => ({
  ...(await original<typeof import("next/navigation")>()),
  usePathname: () => (usePage(), page.route ? `/chat/${page.route}` : "/chat"),
  useRouter: () => ({ push() {}, replace() {} }),
  useSearchParams: () => new URLSearchParams(""),
}));

const conversation = (id: string | null, over = {}) => ({
  sessionKey: id ?? "draft:1", sessionId: id, sessionTitle: "", workspaceId: null,
  workspaceMode: "chat", activeCapability: "", enabledTools: [], knowledgeBases: [],
  llmSelection: null, personaSelection: "", answerBy: null,
  resourceSelection: { skills: [], mcp: [] }, createTarget: null, language: "en", messages: [],
  selectedBranches: {}, isStreaming: false, status: "idle", queuedMessages: [],
  courseProposalUpdates: [], masteryPathId: null, masterySessionMode: null, boundFromKey: null,
  ...over,
});
const update = (state: object, route = page.route) =>
  act(async () => {
    page.state = state as Record<string, unknown>;
    page.route = route;
    window.history.replaceState(null, "", route ? `/chat/${route}` : "/chat");
    page.version += 1;
    page.listeners.forEach((listener) => listener());
  });
const pause = (ms: number) => act(() => new Promise<void>((done) => void setTimeout(done, ms)));
/** As the page does it: the address first, the conversation once it is there. */
async function goTo(id: string | null) {
  await update(page.state, id);
  await pause(20);
  await update(conversation(id));
  await pause(150);
}
const type = (text: string) => replaceComposerText(screen.getByRole("textbox"), text);
const text = () => composerText(screen.getByRole("textbox"));
const attach = (name: string) =>
  act(async () => {
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [new File(["x"], name)] },
    });
  });
const send = () =>
  act(async () => void fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" }));
const lists = (name: string) => document.body.textContent!.includes(name);
const uploaded = (name: string) => ({
  upload_id: `id-${name}`, filename: name, mime_type: "application/pdf", size_bytes: 1,
  expires_at: Date.now() / 1000 + 3600,
});

class StubUploadRequest {
  upload: { onprogress?: (event: { loaded: number }) => void } = {};
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  onloadend?: () => void;
  status = 0;
  response: unknown = null;
  filename = "";
  aborted = false;
  open(_method: string, url: string) {
    const parsed = new URL(url, "http://localhost");
    this.filename = parsed.searchParams.get("filename") ?? "file";
  }
  setRequestHeader() {}
  send() {
    const work = server.onUpload
      ? server.onUpload(this.filename)
      : Promise.resolve(uploaded(this.filename));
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

async function open(id: string | null) {
  page.route = id;
  page.state = conversation(id);
  window.history.replaceState(null, "", id ? `/chat/${id}` : "/chat");
  const { updateRecoveryPrincipal } = await import("@/core/account/recovery-principal");
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: server.user });
  const { AppShellTestProvider } = await import("@/tests/helpers/boundary");
  const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");
  const view = render(
    <AppShellTestProvider>
      <ChatWorkspace />
    </AppShellTestProvider>,
  );
  await pause(300);
  return view;
}

let nowOffset = 0;
const realNow = Date.now;

async function delayAuthCheck(): Promise<() => void> {
  let arrive!: () => void;
  server.known = new Promise<void>((done) => (arrive = done));
  // Expire `fetchAuthStatus`'s 5s cache without firing a principal-change event.
  nowOffset += 10_000;
  return arrive;
}

let stored: Map<string, unknown>;
beforeEach(() => {
  nowOffset = 0;
  vi.spyOn(Date, "now").mockImplementation(() => realNow() + nowOffset);
  window.localStorage.clear();
  stored = installBrowserDatabase();
  server.user = "u1";
  server.known = Promise.resolve();
  server.onUpload = null;
  page.sent = [];
  page.load = async () => undefined;
  server.photo.mockReset().mockImplementation(async (file: File) => file);
  URL.createObjectURL = () => "blob:local";
  URL.revokeObjectURL = () => {};
  vi.stubGlobal("XMLHttpRequest", StubUploadRequest);
  stubFetch(async (request) => {
    if (request.pathname === "/api/auth/status") {
      await server.known;
      return jsonResponse({ enabled: true, authenticated: true, user_id: server.user });
    }
    if (request.pathname === "/api/settings/workspace/registrations") {
      return jsonResponse({ workspaces: [] });
    }
    if (request.pathname.startsWith("/files/uploads/")) {
      return jsonResponse({ exists: true }, 200);
    }
    return undefined;
  });
  page.adapter = new Proxy({}, {
    get: (_, name) =>
      name === "submitUserReply" ? page.reply
        : name === "loadSession" ? () => page.load()
          : name === "sendMessage" ? (content: string) => void page.sent.push(content)
            : () => undefined,
    ownKeys: () => [
      "setTools", "setCapability", "setCreateTarget", "configureSession", "setKBs",
      "setLLMSelection", "setPersonaSelection", "setAnswerBy", "setResourceSelection",
      "sendMessage", "queueMessage", "withdrawQueuedMessage", "cancelStreamingTurn",
      "submitUserReply", "regenerateLastMessage", "resendLastMessage", "deleteTurn", "editMessage",
      "switchBranch", "newSession", "loadSession", "showCachedSession", "loadMessageTrace",
      "releaseMessageTrace", "renameSessionTitle", "setMasteryPathId",
    ],
    getOwnPropertyDescriptor: () => ({ enumerable: true, configurable: true }),
  });
});
afterEach(async () => {
  await vi.dynamicImportSettled();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.resetModules();
});

it("keeps the words and files of each conversation", async () => {
  const view = await open("a");
  type("about a");
  await attach("a.pdf");
  // Before anything was stored after a pause.
  await goTo("b");
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["", false, false]);
  type("about b");
  await attach("b.pdf");
  await goTo("a");
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["about a", true, false]);
  await pause(700);
  await goTo("b");
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["about b", false, true]);
  await goTo(null);
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["", false, false]);
  view.unmount();
});

it.each([20, 700])("keeps what is typed while a new conversation gets its id, after %i ms", async (ms) => {
  const view = await open(null);
  type("Why?");
  await send();
  expect(text()).toBe("");
  type("And then?");
  await attach("a.pdf");
  await pause(ms);
  await update(conversation("s1", { boundFromKey: "draft:1" }), null);
  await pause(ms);
  expect([text(), lists("a.pdf")]).toEqual(["And then?", true]);
  await update(page.state, "s1");
  expect([text(), lists("a.pdf")]).toEqual(["And then?", true]);

  await goTo(null);
  expect([text(), lists("a.pdf")]).toEqual(["", false]);
  await goTo("s1");
  expect([text(), lists("a.pdf")]).toEqual(["And then?", true]);
  view.unmount();
});

it.each(["away", "back"])("adds a photo where it was chosen, with the student %s", async (where) => {
  let finish!: (file: File) => void;
  server.photo.mockReturnValue(new Promise((done) => (finish = done)));
  const view = await open("a");
  type("about a");
  await attach("a.png");
  await goTo("b");
  if (where === "back") await goTo("a");
  await act(async () => finish(new File(["x"], "a.png", { type: "image/png" })));
  await pause(50);
  if (where === "away") {
    expect(lists("a.png")).toBe(false);
    await goTo("a");
  }
  expect(screen.getAllByRole("button", { name: "Remove a.png" })).toHaveLength(1);
  expect(text()).toBe("about a");
  view.unmount();
});

it("finds a file after a reload that arrived while another conversation was open", async () => {
  let finish!: (file: Record<string, unknown>) => void;
  server.onUpload = () => new Promise((done) => (finish = done));
  let view = await open("a");
  await attach("a.pdf");
  await goTo("b");
  await act(async () => finish(uploaded("a.pdf")));
  await pause(50);
  view.unmount();

  vi.resetModules();
  view = await open("a");
  expect(lists("a.pdf")).toBe(true);
  expect(lists("These files were not kept")).toBe(false);
  view.unmount();
});

it("shows nobody the files of the account before", async () => {
  const view = await open("a");
  type("private");
  await attach("a.pdf");
  await pause(700);
  server.user = "u2";
  const { invalidateAuthStatusCache } = await import("@/lib/auth");
  invalidateAuthStatusCache();
  const { updateRecoveryPrincipal } = await import("@/core/account/recovery-principal");
  await act(async () =>
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u2" }));
  await pause(700);
  expect([text(), lists("a.pdf")]).toEqual(["", false]);
  expect([...stored.keys()].filter((key) => key.startsWith("u2:"))).toEqual([]);
  view.unmount();
});

it.each(["here", "away"])("gives an unconfirmed answer back beside what is there, %s", async (where) => {
  let fail!: () => void;
  page.reply = () => new Promise((_, reject) => (fail = () => reject(new Error())));
  const view = await open("a");
  const ask = { ask_user: { questions: [{ id: "q", prompt: "Which?" }] } };
  const asked = conversation("a", {
    isStreaming: true, activeTurnId: "t", messages: [
      { id: 1, role: "user", content: "Why?" },
      { id: 2, role: "assistant", content: "", parentMessageId: 1, events: [{
        type: "tool_result", source: "chat", stage: "", content: "", turn_id: "t", seq: 1,
        timestamp: 1, metadata: { tool_call_id: "c", tool_metadata: ask },
      }] },
    ],
  });
  await update(asked);
  await attach("a.pdf");
  type("The first");
  await send();
  expect(text()).toBe("");
  type("And also");
  await pause(700);
  if (where === "away") await goTo("b");
  await act(async () => fail());
  await pause(50);
  if (where === "away") {
    expect(text()).toBe("");
    await goTo("a");
  }
  expect(text()).toMatch(/^The first\n+And also$/);
  expect(lists("a.pdf")).toBe(true);
  view.unmount();
});

it("keeps what is written in a side chat out of the conversation beside it", async () => {
  const main = await open("a");
  type("about a");
  await attach("a.pdf");
  await pause(700);
  main.unmount();
  const { default: Composer } = await import("@/components/chat/home/StandaloneComposer");
  const side = render(
    <Composer onSubmit={() => {}} onCancelStreaming={() => {}} isStreaming={false} hasMessages />,
  );
  await pause(300);
  expect(text()).toBe("");
  type("aside");
  await pause(700);
  side.unmount();
  await open("a");
  expect([text(), lists("a.pdf")]).toEqual(["about a", true]);
});

it("sends nothing while another conversation is being opened", async () => {
  const view = await open("b");
  type("about b");
  await attach("b.pdf");
  await goTo("a");
  let loaded!: () => void;
  page.load = () => new Promise((done) => (loaded = done));
  await update(page.state, "b");
  await pause(150);
  expect(text()).toBe("about b");
  await send();
  expect([page.sent, text(), lists("b.pdf")]).toEqual([[], "about b", true]);
  await act(async () => loaded());
  await update(conversation("b"));
  await send();
  expect([page.sent, text(), lists("b.pdf")]).toEqual([["about b"], "", false]);
  view.unmount();
});

it("still sends when signing in again has emptied the conversation of the address", async () => {
  const view = await open("a");
  await update(conversation(null), "a");
  await pause(150);
  type("Why?");
  await send();
  expect([page.sent, text()]).toEqual([["Why?"], ""]);
  view.unmount();
});

it("does not send another conversation's words when it was left waiting for a file", async () => {
  const view = await open("b");
  type("about b");
  await goTo("a");
  let finish!: (file: Record<string, unknown>) => void;
  server.onUpload = () => new Promise((done) => (finish = done));
  type("about a");
  await attach("a.pdf");
  await send();
  expect([page.sent, text()]).toEqual([[], "about a"]);
  await goTo("b");
  await act(async () => finish(uploaded("a.pdf")));
  await pause(50);
  expect([page.sent, text()]).toEqual([[], "about b"]);
  await goTo("a");
  expect([page.sent, text(), lists("a.pdf")]).toEqual([[], "about a", true]);
  view.unmount();
});

it.each(["here", "away"])("does not bring back what was sent before its draft arrived, %s", async (where) => {
  const view = await open("a");
  type("about a");
  await attach("a.pdf");
  await pause(700);
  await goTo("b");
  const arrive = await delayAuthCheck();
  await goTo("a");
  expect([text(), lists("a.pdf")]).toEqual(["about a", false]);
  await send();
  expect([page.sent, text()]).toEqual([["about a"], ""]);
  if (where === "away") await goTo("b");
  await act(async () => arrive());
  await pause(700);
  if (where === "away") await goTo("a");
  expect([text(), lists("a.pdf")]).toEqual(["", true]);
  await goTo("b");
  await goTo("a");
  expect([page.sent, text(), lists("a.pdf")]).toEqual([["about a"], "", true]);
  view.unmount();
});

it("does not bring back the first question of a conversation that got its id meanwhile", async () => {
  const view = await open(null);
  type("Why?");
  await attach("a.pdf");
  await pause(700);
  await goTo("b");
  const arrive = await delayAuthCheck();
  await goTo(null);
  await send();
  await update(conversation("s1", { boundFromKey: "draft:1" }), null);
  await update(page.state, "s1");
  await act(async () => arrive());
  await pause(700);
  expect([page.sent, text(), lists("a.pdf")]).toEqual([["Why?"], "", true]);
  await goTo(null);
  expect([text(), lists("a.pdf")]).toEqual(["", false]);
  await goTo("s1");
  expect([text(), lists("a.pdf")]).toEqual(["", true]);
  view.unmount();
});
