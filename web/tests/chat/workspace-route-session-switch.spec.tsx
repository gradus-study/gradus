// MIT-licensed project file (not derived from DeepTutor sources).
// Address changes load the routed conversation through the persistent layout and route controller.
// Next's own navigation hooks read the address from the contexts its router provides.
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { AppRouterContext } from "next/dist/shared/lib/app-router-context.shared-runtime";
import {
  PathParamsContext,
  PathnameContext,
  SearchParamsContext,
} from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import ChatLayout from "@/app/(workspace)/chat/layout";
import ChatIndexPage from "@/app/(workspace)/chat/page";
import ChatSessionPage from "@/app/(workspace)/chat/[sessionId]/page";
import { subscribeNotifications } from "@/lib/notifications";
import { waitForComposerEditor, replaceComposerText } from "@/tests/helpers/composer-editor";
import {
  ChatProviders,
  admit,
  chat,
  cleanupChatPage,
  commands,
  lastUsedSocket,
  mainComposer,
  recorded,
  saveSession,
  saved,
  sendFromComposer,
  server,
  setupChatPage,
  settle,
  streamed,
} from "./helpers/chat-page";

vi.mock("next/dynamic", async () => (await import("./helpers/chat-page-route")).appDynamic());

const router = {
  back: vi.fn(),
  forward: vi.fn(),
  refresh: vi.fn(),
  push: vi.fn(),
  replace: vi.fn(),
  prefetch: vi.fn(),
  bfcacheId: "test-page",
};

/** The chat layout at an address, inside the contexts Next's router gives it. */
function At({ path }: { path: string }) {
  const url = new URL(path, "http://localhost");
  const sessionId = /^\/chat\/([^/]+)$/.exec(url.pathname)?.[1];
  return (
    <AppRouterContext.Provider value={router}>
      <PathnameContext.Provider value={url.pathname}>
        <PathParamsContext.Provider value={sessionId ? { sessionId } : {}}>
          <SearchParamsContext.Provider value={url.searchParams}>
            <ChatProviders>
              <ChatLayout>{sessionId ? <ChatSessionPage /> : <ChatIndexPage />}</ChatLayout>
            </ChatProviders>
          </SearchParamsContext.Provider>
        </PathParamsContext.Provider>
      </PathnameContext.Provider>
    </AppRouterContext.Provider>
  );
}

async function openAt(path: string) {
  window.history.replaceState(null, "", path);
  const view = render(<At path={path} />);
  await waitForComposerEditor();
  await settle();
  return {
    view,
    async go(next: string) {
      window.history.pushState(null, "", next);
      await act(async () => view.rerender(<At path={next} />));
      await settle();
    },
  };
}

const transcript = () => document.querySelector<HTMLElement>("[data-chat-scroll-root]");

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("updates ChatWorkspace via real ChatLayout and useChatRouteSession when the address changes", async () => {
    saveSession("real-route-42", [saved(1, "user", "Hello there")]);
    const { go } = await openAt("/chat");
    const composer = mainComposer();
    expect(recorded.some((call) => call.pathname.startsWith("/api/sessions/real-route-42"))).toBe(false);

    await go("/chat/real-route-42");
    await waitFor(() => expect(chat.state.sessionId).toBe("real-route-42"));
    await waitFor(() => expect(transcript()).toHaveTextContent("Hello there"));
    // The layout keeps one workspace across both pages.
    expect(mainComposer()).toBe(composer);

    await go("/chat");
    await waitFor(() => expect(chat.state.sessionId).toBeNull());
    expect(chat.state.sessionKey).toMatch(/^draft/);
    expect(transcript()).toBeNull();
    expect(mainComposer()).toBe(composer);
  });

  describe("a message the composer sends", () => {
    const reload = vi.fn();
    let notices: string[];

    beforeEach(() => {
      reload.mockReset();
      // jsdom cannot reload; everything else is the page's own address.
      const real = window.location;
      vi.stubGlobal(
        "location",
        new Proxy({}, {
          get: (_, key) => {
            if (key === "reload") return reload;
            const value = Reflect.get(real, key, real);
            return typeof value === "function" ? value.bind(real) : value;
          },
        }),
      );
      notices = [];
      onTestFinished(subscribeNotifications((notice) => void notices.push(notice.message)));
      saveSession("s1", [saved(1, "user", "Hello there"), saved(2, "assistant", "Hi.", 1)]);
    });

    /** The server no longer speaks this page's version of the turn protocol. */
    const refuseVersion = () =>
      act(async () =>
        lastUsedSocket().receive({
          type: "protocol_error",
          error_code: "unsupported_protocol_version",
          message: "This page is out of date.",
          retryable: false,
          session_id: "",
          turn_id: "",
        }));

    async function write(content: string) {
      const textbox = screen.getByRole("textbox");
      await act(async () => replaceComposerText(textbox, content));
      await act(async () => {
        fireEvent.keyDown(textbox, { key: "Enter" });
      });
      await settle();
    }

    it("counts as saving what was chosen before it", async () => {
      await openAt("/chat/s1");
      // Anything but writing counts as a choice that a reload would lose.
      fireEvent.click(within(transcript()!).getByText("Hi."));
      await sendFromComposer("Why?");
      await admit("t1");
      await streamed("t1", "done", { status: "completed", user_message_id: 3, assistant_message_id: 4 });

      // Only writing since: once the refused message is kept, a reload loses nothing.
      await write("And then?");
      await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
      await refuseVersion();
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
      expect(notices).not.toContain("This page has been updated. Please refresh.");
    });

    it("does not count one that waits for the running reply", async () => {
      await openAt("/chat/s1");
      await sendFromComposer("Why?");
      await admit("t1");
      fireEvent.click(within(transcript()!).getByText("Hi."));
      // Queued behind the running reply; it goes out by itself when that ends.
      await write("And then?");
      expect(commands("start_turn")).toHaveLength(1);
      await streamed("t1", "done", { status: "completed", user_message_id: 3, assistant_message_id: 4 });
      await waitFor(() => expect(commands("start_turn")).toHaveLength(2));
      await refuseVersion();

      await waitFor(() =>
        expect(notices).toContain("This page has been updated. Please refresh."));
      expect(reload).not.toHaveBeenCalled();
    });
  });

  it("names one conversation to the side panel before and after it loads", async () => {
    // A changing key makes the panel stash its tabs and drop the reader that the address restored.
    saveSession("s1", [saved(1, "user", "Hello there")]);
    let release!: () => void;
    server.read = () => new Promise<void>((resolve) => (release = resolve));
    await openAt("/chat/s1?readerBook=kb1.book&readerPage=12");
    const readerTab = () => screen.queryAllByRole("button", { name: "Reading" });
    await waitFor(() => expect(readerTab()).toHaveLength(1));
    expect(transcript()).toBeNull();

    await act(async () => release());
    await waitFor(() => expect(chat.state.sessionId).toBe("s1"));
    await waitFor(() => expect(transcript()).toHaveTextContent("Hello there"));
    expect(readerTab()).toHaveLength(1);
  });
});
