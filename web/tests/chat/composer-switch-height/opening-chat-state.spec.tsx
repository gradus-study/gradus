// MIT-licensed project file (not derived from DeepTutor sources).
// Opening state cleanup across chat navigation failures, on the real chat page and chat state.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useOpeningChatSession } from "@/hooks/useOpeningChatSession";
import {
  OPENING_CHAT_TIMEOUT_MS,
  beginOpeningChatSession,
  clearOpeningChatSession,
  openingChatSession,
} from "@/lib/chat-opening";
import { navigateTask } from "@/lib/workspace-scope";
import {
  cleanupChatPage,
  goTo,
  isComposerPinned,
  openChat,
  recorded,
  saveSession,
  setupChatPage,
} from "../helpers/chat-page";

vi.mock("next/navigation", async (importOriginal) =>
  (await import("../helpers/chat-page-route")).chatNavigation(importOriginal));
vi.mock("next/dynamic", async () => (await import("../helpers/chat-page-route")).appDynamic());

function OpeningProbe() {
  const opening = useOpeningChatSession();
  return <span data-testid="opening-probe">{opening ?? "none"}</span>;
}

describe("opening a conversation", () => {
  beforeEach(() => {
    setupChatPage();
    for (const id of ["session-x", "session-y"]) saveSession(id);
  });
  afterEach(async () => {
    await cleanupChatPage();
    clearOpeningChatSession();
  });

  it("clears opening state on mount and on in-app navigation without beginOpeningChatSession (no soft-lock)", async () => {
    // Simulate external entry to /chat/session-x with an opening mark set.
    beginOpeningChatSession("session-x");
    await openChat("session-x");

    // Mount effect clears the matching opening mark, well before its own time limit.
    expect(openingChatSession()).toBeNull();
    expect(isComposerPinned()).toBe(false);

    // An in-app move to session-y that set no opening mark.
    await goTo("session-y");

    // Once session-y finishes loading, the page is not left loading.
    await waitFor(() => {
      expect(recorded.some((call) => call.pathname === "/api/sessions/session-y")).toBe(true);
      expect(isComposerPinned()).toBe(false);
    });
  });

  it("clears opening state when navigating back to /chat (null sessionId) or calling clearOpeningChatSession(null)", async () => {
    // Direct helper check: null clears opening state.
    beginOpeningChatSession("session-z");
    clearOpeningChatSession(null);
    const probe = render(<OpeningProbe />);
    expect(probe.getByTestId("opening-probe").textContent).toBe("none");
    probe.unmount();

    await openChat("session-x");
    await waitFor(() => expect(isComposerPinned()).toBe(false));

    // An opening in flight (e.g. the student clicked session-y, then went back to /chat).
    await act(async () => {
      beginOpeningChatSession("session-y");
    });
    expect(isComposerPinned()).toBe(true);

    await goTo(null);
    // At once, not after the opening mark's own time limit.
    expect(openingChatSession()).toBeNull();
    expect(isComposerPinned()).toBe(false);
  });

  it("clears opening state immediately if router.push rejects or throws, and via timeout if push silently fails", async () => {
    await openChat();
    // From an address outside the chat, the page asks the router to go to one.
    await act(async () => window.history.replaceState(null, "", "/notes"));
    const view = render(<OpeningProbe />);
    const probe = view.getByTestId("opening-probe");

    // 1. Synchronous throw from push clears opening state right away.
    expect(() =>
      act(() => {
        navigateTask("/chat/push-throws", () => {
          throw new Error("navigation blocked");
        });
      }),
    ).toThrow("navigation blocked");
    await act(async () => {});
    expect(probe.textContent).toBe("none");
    expect(isComposerPinned()).toBe(false);

    // 2. Rejected Promise from push clears opening state as soon as it rejects.
    await act(async () => {
      navigateTask("/chat/push-rejects", () => Promise.reject(new Error("aborted")));
      await Promise.resolve();
    });
    expect(probe.textContent).toBe("none");
    expect(isComposerPinned()).toBe(false);

    // 3. Silent push failure (the address never changes) recovers via timeout.
    vi.useFakeTimers();
    try {
      act(() => {
        navigateTask("/chat/push-silent-noop", vi.fn());
      });
      expect(probe.textContent).toBe("push-silent-noop");
      expect(isComposerPinned()).toBe(true);

      act(() => {
        vi.advanceTimersByTime(OPENING_CHAT_TIMEOUT_MS);
      });
      expect(probe.textContent).toBe("none");
      expect(isComposerPinned()).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});
