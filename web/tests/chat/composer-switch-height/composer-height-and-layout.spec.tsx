// MIT-licensed project file (not derived from DeepTutor sources).
// Composer height, editor readiness, and layout continuity.
import { setImmediate as nextTurn } from "node:timers/promises";
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import MarkdownEditorImpl from "@/components/editor/MarkdownEditorImpl";
import { useLazyMarkdownEditor } from "@/components/editor/useLazyMarkdownEditor";
import { installBrowserDatabase, waitForBrowserDatabase } from "@/tests/helpers/browser-database";
import { replaceComposerText } from "@/tests/helpers/composer-editor";
import {
  cleanupChatPage,
  composerSpacer,
  goTo,
  isComposerPinned,
  mainComposer,
  openChat,
  saveSession,
  server,
  setupChatPage,
} from "../helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("../helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("../helpers/chat-page-route")).appDynamic());

describe("composer height and switch stability", () => {
  beforeEach(setupChatPage);
  afterEach(cleanupChatPage);

  it("finishes saving the unmounted composer's draft before releasing its browser globals", async () => {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    let writing!: () => void;
    const started = new Promise<void>((resolve) => (writing = resolve));
    const records = installBrowserDatabase({
      transaction(mode) {
        if (mode !== "readwrite") return;
        writing();
        return held;
      },
    });
    await openChat();
    await act(() => waitForBrowserDatabase());
    act(() => replaceComposerText(screen.getByRole("textbox"), "Keep this unsent question"));
    const socket = globalThis.WebSocket;

    let finished = false;
    const cleaning = cleanupChatPage().then(() => {
      finished = true;
    });
    await started;
    await vi.dynamicImportSettled();
    await nextTurn();
    try {
      expect(finished).toBe(false);
      expect(globalThis.WebSocket).toBe(socket);
      expect([...records.values()]).toEqual([]);
    } finally {
      release();
      await cleaning;
    }

    expect([...records.values()]).toEqual([
      { text: "Keep this unsent question", attachments: [] },
    ]);
    expect(finished).toBe(true);
  });

  it("caches MarkdownEditorImpl in useLazyMarkdownEditor so subsequent mounts skip the textarea fallback", async () => {
    const statuses: string[] = [];
    function Probe() {
      const { status, Editor } = useLazyMarkdownEditor();
      statuses.push(`${status}:${Boolean(Editor)}`);
      return <div data-status={status} />;
    }

    const first = render(<Probe />);
    await waitFor(() => {
      expect(
        first.container.querySelector("[data-status]")?.getAttribute("data-status"),
      ).toBe("ready");
    });
    first.unmount();

    statuses.length = 0;
    const second = render(<Probe />);
    expect(statuses[0]).toBe("ready:true");
    second.unmount();
  });

  it("applies composer height synchronously on mount and updates minHeight and maxHeight", async () => {
    const { container, rerender, unmount } = render(
      <MarkdownEditorImpl
        value=""
        onChange={vi.fn()}
        variant="composer"
        minHeight={64}
      />,
    );

    const host = container.firstElementChild as HTMLElement;
    expect(host.style.height).toBe("64px");

    rerender(
      <MarkdownEditorImpl
        value=""
        onChange={vi.fn()}
        variant="composer"
        minHeight={28}
      />,
    );

    await waitFor(() => {
      expect(host.style.height).toBe("28px");
    });

    rerender(
      <MarkdownEditorImpl
        value=""
        onChange={vi.fn()}
        variant="composer"
        minHeight={100}
        maxHeight={200}
      />,
    );
    await waitFor(() => {
      expect(host.style.maxHeight).toBe("200px");
      expect(host.style.height).toBe("100px");
    });

    rerender(
      <MarkdownEditorImpl
        value=""
        onChange={vi.fn()}
        variant="composer"
        minHeight={100}
        maxHeight={80}
      />,
    );
    await waitFor(() => {
      expect(host.style.maxHeight).toBe("80px");
      expect(host.style.height).toBe("80px");
    });
    unmount();
  });

  it("pins the composer immediately while loading an existing session from an empty chat", async () => {
    saveSession("existing-session-1");
    let release!: () => void;
    server.read = () => new Promise<void>((resolve) => (release = resolve));

    await openChat();
    expect(document.querySelector("[data-chat-scroll-root]")).toBeNull();
    expect(isComposerPinned()).toBe(false);
    // Not docked in a pane: it keeps the page's own margins.
    expect(mainComposer().className).toContain("px-6");
    expect(composerSpacer().style.flexGrow).toBe("1.4");
    expect(composerSpacer().style.transition).toBe("flex-grow 650ms cubic-bezier(0.16, 1, 0.3, 1)");

    await goTo("existing-session-1");

    // Still reading the conversation: the composer is already at the bottom in the thread's
    // max-w-[960px] box, and the spacer does not animate while the page switches.
    expect(isComposerPinned()).toBe(true);
    expect(mainComposer().className).toContain("max-w-[960px]");
    expect(mainComposer().className).toContain("px-6");
    expect(document.querySelector("[data-chat-scroll-root]")).toBeNull();
    expect(composerSpacer().style.transition).toBe("");

    release();
    await waitFor(() => expect(isComposerPinned()).toBe(false));
  });
});
