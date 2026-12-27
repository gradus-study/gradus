// MIT-licensed project file (not derived from DeepTutor sources).
// Opening state cleanup across chat navigation failures.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { cleanupComposerWorkspace, makeAdapter, mockModule, mockWorkspaceShell, resetComposerWorkspace } from "@/tests/helpers/composer-workspace";

initI18n("en");

describe("composer height and switch stability", () => {
  beforeEach(resetComposerWorkspace);
  afterEach(cleanupComposerWorkspace);

  it("clears opening state on mount and on in-app navigation without beginOpeningChatSession (no soft-lock)", async () => {
    vi.resetModules();

    let routeSessionId: string | null = "session-x";
    const adapter = makeAdapter({
      sessionId: "session-x",
      sessionKey: "session:session-x",
    });

    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => routeSessionId,
    });

    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        composerRef: React.RefObject<HTMLDivElement | null>;
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        return (
          <div
            ref={(node) => {
              props.composerRef.current = node;
            }}
            data-testid="mock-composer"
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const { beginOpeningChatSession, clearOpeningChatSession } = await import(
      "@/lib/chat-opening"
    );
    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    // Simulate external entry to /chat/session-x with an opening mark set.
    beginOpeningChatSession("session-x");

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");

    // Mount effect clears the matching openingSessionId.
    await waitFor(() => {
      expect(composer.getAttribute("data-pinned")).toBe("false");
    });

    // Simulate in-app router.push('/chat/session-y') without calling beginOpeningChatSession.
    routeSessionId = "session-y";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    // Once session-y finishes loading, effectiveSessionLoading must exit (not soft-locked).
    await waitFor(() => {
      expect(adapter.loadSession).toHaveBeenCalledWith(
        "session-y",
        expect.objectContaining({ revalidate: false }),
      );
      expect(composer.getAttribute("data-pinned")).toBe("false");
    });

    view.unmount();
    clearOpeningChatSession();
  });

  it("clears opening state when navigating back to /chat (null sessionId) or calling clearOpeningChatSession(null)", async () => {
    vi.resetModules();

    let routeSessionId: string | null = "session-x";
    const adapter = makeAdapter({
      sessionId: "session-x",
      sessionKey: "session:session-x",
    });

    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => routeSessionId,
    });

    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        composerRef: React.RefObject<HTMLDivElement | null>;
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        return (
          <div
            ref={(node) => {
              props.composerRef.current = node;
            }}
            data-testid="mock-composer"
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const {
      beginOpeningChatSession,
      clearOpeningChatSession,
    } = await import("@/lib/chat-opening");
    const { useOpeningChatSession } = await import("@/hooks/useOpeningChatSession");
    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    // Direct helper check: null clears opening state.
    beginOpeningChatSession("session-z");
    clearOpeningChatSession(null);

    function OpeningProbe() {
      const opening = useOpeningChatSession();
      return <span data-testid="opening-probe">{opening ?? "none"}</span>;
    }
    const probe = render(<OpeningProbe />);
    expect(probe.getByTestId("opening-probe").textContent).toBe("none");
    probe.unmount();

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");

    // Simulate an in-flight opening mark (e.g. user clicked session-y, then cancelled back to /chat).
    await act(async () => {
      beginOpeningChatSession("session-y");
    });
    expect(composer.getAttribute("data-pinned")).toBe("true");

    routeSessionId = null;
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    await waitFor(() => {
      expect(composer.getAttribute("data-pinned")).toBe("false");
    });

    view.unmount();
    clearOpeningChatSession();
  });

  it("clears opening state immediately if router.push rejects or throws, and via timeout if push silently fails", async () => {
    vi.resetModules();

    const adapter = makeAdapter();
    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => null,
    });

    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        composerRef: React.RefObject<HTMLDivElement | null>;
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        return (
          <div
            ref={(node) => {
              props.composerRef.current = node;
            }}
            data-testid="mock-composer"
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const { navigateTask } = await import("@/lib/workspace-scope");
    const {
      OPENING_CHAT_TIMEOUT_MS,
      clearOpeningChatSession,
    } = await import("@/lib/chat-opening");
    const { useOpeningChatSession } = await import("@/hooks/useOpeningChatSession");
    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    function OpeningProbe() {
      const opening = useOpeningChatSession();
      return <span data-testid="opening-probe">{opening ?? "none"}</span>;
    }

    let view!: ReturnType<typeof render>;
    await act(async () => {
      view = render(
        <>
          <OpeningProbe />
          <ChatWorkspace />
        </>,
      );
    });
    const composer = view.getByTestId("mock-composer");
    const probe = view.getByTestId("opening-probe");

    // 1. Synchronous throw from push clears opening state right away.
    expect(() =>
      act(() => {
        navigateTask("/chat/push-throws", () => {
          throw new Error("navigation blocked");
        });
      }),
    ).toThrow("navigation blocked");
    expect(probe.textContent).toBe("none");
    expect(composer.getAttribute("data-pinned")).toBe("false");

    // 2. Rejected Promise from push clears opening state as soon as it rejects.
    await act(async () => {
      navigateTask("/chat/push-rejects", () => Promise.reject(new Error("aborted")));
      await Promise.resolve();
    });
    expect(probe.textContent).toBe("none");
    expect(composer.getAttribute("data-pinned")).toBe("false");

    // 3. Silent push failure (route param never updates) recovers via timeout.
    vi.useFakeTimers();
    try {
      act(() => {
        navigateTask("/chat/push-silent-noop", vi.fn());
      });
      expect(probe.textContent).toBe("push-silent-noop");
      expect(composer.getAttribute("data-pinned")).toBe("true");

      act(() => {
        vi.advanceTimersByTime(OPENING_CHAT_TIMEOUT_MS);
      });
      expect(probe.textContent).toBe("none");
      expect(composer.getAttribute("data-pinned")).toBe("false");
    } finally {
      vi.useRealTimers();
    }

    view.unmount();
    clearOpeningChatSession();
  });
});
