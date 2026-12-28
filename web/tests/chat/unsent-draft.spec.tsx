// MIT-licensed project file (not derived from DeepTutor sources).
// What the student has not sent yet, in the real composer and chat state, while the page goes from
// one conversation to another.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { composerText, replaceComposerText } from "../helpers/composer-editor";
import { installBrowserDatabase } from "../helpers/browser-database";
import {
  admit,
  askUser,
  chat,
  cleanupChatPage,
  commands,
  goTo,
  openChat,
  saveSession,
  saved,
  server,
  setupChatPage,
  uploaded,
  type Json,
} from "./helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("./helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

const NOW = Date.UTC(2099, 0, 2, 3, 4, 5);
let dateClockFrozen = false;
let elapsedSinceAuthExpired = 0;
const pause = (ms: number) =>
  act(async () => {
    await new Promise<void>((done) => void setTimeout(done, ms));
    if (dateClockFrozen) {
      elapsedSinceAuthExpired += ms;
      vi.setSystemTime(NOW + 10_000 + elapsedSinceAuthExpired);
    }
  });
const type = (text: string) => replaceComposerText(screen.getByRole("textbox"), text);
const text = () => composerText(screen.getByRole("textbox"));
const attach = (file: File | string) =>
  act(async () => {
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [typeof file === "string" ? new File(["x"], file) : file] },
    });
  });
/** Press Enter, and leave what it sends time to reach the connection. */
const send = async () => {
  await act(async () => void fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" }));
  await pause(200);
};
/** Whether the composer holds the file: the transcript can name it too, once it is sent. */
const lists = (name: string) => screen.queryByRole("button", { name: `Remove ${name}` }) !== null;
const sent = () => commands("start_turn").map((command) => command.content);

type View = Awaited<ReturnType<typeof openChat>>;
let view: View;
/** Go to another conversation, and let the page settle there. */
async function visit(id: string | null) {
  await goTo(id);
  await pause(150);
}
async function open(id: string | null) {
  view = await openChat(id ?? undefined);
  await pause(300);
  return view;
}

/** The browser's image decoder: a photo is measured when a test says so. */
const decoder = { waiting: [] as (() => void)[] };
class SlowImage {
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  naturalWidth = 0;
  naturalHeight = 0;
  set src(_url: string) {
    decoder.waiting.push(() => {
      this.naturalWidth = 64;
      this.naturalHeight = 48;
      this.onload?.();
    });
  }
}

/** The server cannot say for a while who is signed in, once the page asks it again. */
function delayAuthCheck(): () => void {
  vi.setSystemTime(NOW + 10_000);
  dateClockFrozen = true;
  elapsedSinceAuthExpired = 0;
  let arrive!: () => void;
  server.authKnown = new Promise<void>((done) => (arrive = done));
  return arrive;
}

let stored: Map<string, unknown>;
beforeEach(() => {
  setupChatPage();
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  dateClockFrozen = false;
  elapsedSinceAuthExpired = 0;
  stored = installBrowserDatabase();
  decoder.waiting = [];
  URL.createObjectURL = () => "blob:local";
  URL.revokeObjectURL = () => {};
  for (const id of ["a", "b"]) saveSession(id);
});
afterEach(async () => {
  if (vi.isFakeTimers()) {
    // What waits on a timer, such as storing a draft, finishes before the next test.
    await act(() => vi.runOnlyPendingTimersAsync());
    vi.useRealTimers();
  }
  await vi.dynamicImportSettled();
  vi.restoreAllMocks();
  await cleanupChatPage();
});

it("keeps the words and files of each conversation", async () => {
  await open("a");
  type("about a");
  await attach("a.pdf");
  // Before anything was stored after a pause.
  await visit("b");
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["", false, false]);
  type("about b");
  await attach("b.pdf");
  await visit("a");
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["about a", true, false]);
  await pause(700);
  await visit("b");
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["about b", false, true]);
  await visit(null);
  expect([text(), lists("a.pdf"), lists("b.pdf")]).toEqual(["", false, false]);
  view.unmount();
});

it.each([20, 700])("keeps what is typed while a new conversation gets its id, after %i ms", async (ms) => {
  await open(null);
  type("Why?");
  await send();
  expect(text()).toBe("");
  expect(sent()).toEqual(["Why?"]);
  type("And then?");
  await attach("a.pdf");
  await pause(ms);
  // The server names the conversation.
  await admit("t1");
  saveSession("s1", [saved(1, "user", "Why?")]);
  await pause(ms);
  // The page moves to the conversation's own address by itself.
  expect(window.location.pathname).toBe("/chat/s1");
  expect([text(), lists("a.pdf")]).toEqual(["And then?", true]);

  await visit(null);
  expect([text(), lists("a.pdf")]).toEqual(["", false]);
  await visit("s1");
  expect([text(), lists("a.pdf")]).toEqual(["And then?", true]);
  view.unmount();
});

it.each(["away", "back"])("adds a photo where it was chosen, with the student %s", async (where) => {
  vi.stubGlobal("Image", SlowImage);
  await open("a");
  type("about a");
  await attach(new File(["x"], "a.png", { type: "image/png" }));
  await visit("b");
  if (where === "back") await visit("a");
  await act(async () => decoder.waiting.splice(0).forEach((done) => done()));
  await pause(50);
  if (where === "away") {
    expect(lists("a.png")).toBe(false);
    await visit("a");
  }
  expect(screen.getAllByRole("button", { name: "Remove a.png" })).toHaveLength(1);
  expect(text()).toBe("about a");
  view.unmount();
});

it("finds a file after a reload that arrived while another conversation was open", async () => {
  let finish!: (file: Json) => void;
  server.upload = () => new Promise((done) => (finish = done));
  await open("a");
  await attach("a.pdf");
  await visit("b");
  await act(async () => finish(uploaded("a.pdf")));
  await pause(50);
  view.unmount();

  // A reload: the page starts again from what the browser stored.
  await open("a");
  expect(lists("a.pdf")).toBe(true);
  expect(screen.queryByText(/These files were not kept/)).toBeNull();
  view.unmount();
});

it("shows nobody the files of the account before", async () => {
  await open("a");
  type("private");
  await attach("a.pdf");
  await pause(700);
  server.user = "u2";
  const { invalidateAuthStatusCache } = await import("@/lib/auth");
  await act(async () => invalidateAuthStatusCache());
  const { updateRecoveryPrincipal } = await import("@/core/account/recovery-principal");
  await act(async () =>
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: "u2" }));
  await pause(700);
  expect([text(), lists("a.pdf")]).toEqual(["", false]);
  expect([...stored.keys()].filter((key) => key.startsWith("u2:"))).toEqual([]);
  view.unmount();
});

it.each(["here", "away"])("gives an unconfirmed answer back beside what is there, %s", async (where) => {
  await open("a");
  type("Why?");
  await send();
  // The tutor asks back, and waits.
  await admit("t", "a");
  await askUser("t", "a");
  await screen.findByText("Which one?");
  await attach("a.pdf");
  // The server never confirms the answer: the page gives up waiting after a while.
  vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ["setTimeout", "clearTimeout"] });
  type("The first");
  await send();
  expect(commands("submit_user_reply")).toMatchObject([{ text: "The first" }]);
  expect(text()).toBe("");
  type("And also");
  await pause(700);
  if (where === "away") await visit("b");
  await act(() => vi.advanceTimersByTimeAsync(30_000));
  await pause(50);
  if (where === "away") {
    expect(text()).toBe("");
    await visit("a");
  }
  expect(text()).toMatch(/^The first\n+And also$/);
  expect(lists("a.pdf")).toBe(true);
  view.unmount();
});

it("keeps what is written in a side chat out of the conversation beside it", async () => {
  await open("a");
  type("about a");
  await attach("a.pdf");
  await pause(700);
  view.unmount();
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
  await open("b");
  type("about b");
  await attach("b.pdf");
  await visit("a");
  // Reading b again takes until the test lets it.
  let loaded!: () => void;
  server.read = (id) =>
    id === "b" ? new Promise<void>((done) => (loaded = done)) : Promise.resolve();
  await visit("b");
  expect(text()).toBe("about b");
  await send();
  expect([sent(), text(), lists("b.pdf")]).toEqual([[], "about b", true]);
  await act(async () => loaded());
  await pause(150);
  await send();
  await pause(50);
  expect([sent(), text(), lists("b.pdf")]).toEqual([["about b"], "", false]);
  view.unmount();
});

it("still sends when signing in again has emptied the conversation of the address", async () => {
  await open("a");
  // Signed out and in again: the page forgets the conversations it had.
  const { updateRecoveryPrincipal } = await import("@/core/account/recovery-principal");
  await act(async () => updateRecoveryPrincipal({ enabled: true, authenticated: false }));
  await act(async () =>
    updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: server.user }));
  await pause(150);
  type("Why?");
  await send();
  await pause(50);
  expect([sent(), text()]).toEqual([["Why?"], ""]);
  view.unmount();
});

it("does not send another conversation's words when it was left waiting for a file", async () => {
  await open("b");
  type("about b");
  await visit("a");
  let finish!: (file: Json) => void;
  server.upload = () => new Promise((done) => (finish = done));
  type("about a");
  await attach("a.pdf");
  await send();
  expect([sent(), text()]).toEqual([[], "about a"]);
  await visit("b");
  await act(async () => finish(uploaded("a.pdf")));
  await pause(50);
  expect([sent(), text()]).toEqual([[], "about b"]);
  await visit("a");
  expect([sent(), text(), lists("a.pdf")]).toEqual([[], "about a", true]);
  view.unmount();
});

it.each(["here", "away"])("does not bring back what was sent before its draft arrived, %s", async (where) => {
  await open("a");
  type("about a");
  await attach("a.pdf");
  await pause(700);
  await visit("b");
  const arrive = delayAuthCheck();
  await visit("a");
  expect([text(), lists("a.pdf")]).toEqual(["about a", false]);
  await send();
  expect([sent(), text()]).toEqual([["about a"], ""]);
  if (where === "away") await visit("b");
  await act(async () => arrive());
  await pause(700);
  if (where === "away") await visit("a");
  expect([text(), lists("a.pdf")]).toEqual(["", true]);
  await visit("b");
  await visit("a");
  expect([sent(), text(), lists("a.pdf")]).toEqual([["about a"], "", true]);
  view.unmount();
});

it("does not bring back the first question of a conversation that got its id meanwhile", async () => {
  await open(null);
  type("Why?");
  await attach("a.pdf");
  await pause(700);
  await visit("b");
  const arrive = delayAuthCheck();
  await visit(null);
  await send();
  await admit("t1");
  saveSession("s1", [saved(1, "user", "Why?")]);
  await pause(150);
  expect(window.location.pathname).toBe("/chat/s1");
  await act(async () => arrive());
  await pause(700);
  expect([sent(), text(), lists("a.pdf")]).toEqual([["Why?"], "", true]);
  await visit(null);
  expect([text(), lists("a.pdf")]).toEqual(["", false]);
  await visit("s1");
  expect([text(), lists("a.pdf")]).toEqual(["", true]);
  view.unmount();
});
