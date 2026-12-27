// MIT-licensed project file (not derived from DeepTutor sources).
// Conversation navigation locks course actions during failed loads and preserves mounted page controls.
import { ChatState } from "@/features/chat/ChatStateAdapter";
import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanupSessionSwitch, makeAdapter, mockCommonDeps, mockModule, setupSessionSwitch } from "./helpers/workspace-session-switch";

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupSessionSwitch);
  afterEach(cleanupSessionSwitch);

  it("keeps CourseChip disabled when sessionLoadFailed is true and route sessionId disagrees with adapter state", async () => {
    vi.resetModules();

    let rejectLoad!: (err: Error) => void;
    const loadPromise = new Promise<never[]>((_, reject) => {
      rejectLoad = reject;
    });

    let routeSessionId: string | null = "session-a";
    const adapter = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
    });
    adapter.loadSession = vi.fn(async (id: string) => {
      if (id === "session-b") {
        return loadPromise;
      }
      adapter.state.sessionId = id;
      adapter.state.sessionKey = `session:${id}`;
      return [];
    });

    mockCommonDeps({
      useAdapter: () => adapter,
      getRouteSessionId: () => routeSessionId,
      uiLayout: "tm",
    });
    mockModule("next/dynamic", () => ({
      default: () => () => null,
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: () => <div data-testid="mock-composer" />,
    }));
    mockModule("@/features/ui-layout/tm/course/CourseChip", () => ({
      CourseChip: (props: { disabled?: boolean; sessionId?: string | null }) => (
        <button
          type="button"
          data-testid="mock-course-chip"
          disabled={Boolean(props.disabled)}
          data-session-id={props.sessionId ?? ""}
        />
      ),
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );
    const view = render(<ChatWorkspace />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });

    const chip = view.getByTestId("mock-course-chip") as HTMLButtonElement;
    expect(chip.disabled).toBe(false);
    expect(chip.getAttribute("data-session-id")).toBe("session-a");

    // Navigate to /chat/session-b; chip must lock immediately during loading.
    routeSessionId = "session-b";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });
    expect(chip.disabled).toBe(true);
    expect(chip.getAttribute("data-session-id")).toBe("session-b");

    // Load fails: URL is still /chat/session-b while adapter holds session-a.
    // Chip must remain disabled so it cannot act on the mismatched session.
    await act(async () => {
      rejectLoad(new Error("boom"));
      await loadPromise.catch(() => undefined);
    });
    expect(chip.disabled).toBe(true);
    expect(chip.getAttribute("data-session-id")).toBe("session-b");

    view.unmount();
  });

  it("drives ChatLayout and ChatWorkspace across /chat <-> /chat/[sessionId] via real next/navigation contexts", async () => {
    vi.resetModules();

    const { AppRouterContext } = await import(
      "next/dist/shared/lib/app-router-context.shared-runtime"
    );
    const { PathParamsContext, PathnameContext, SearchParamsContext } =
      await import(
        "next/dist/shared/lib/hooks-client-context.shared-runtime"
      );

    const adapter = makeAdapter({
      sessionId: null,
      sessionKey: "draft:general",
    });

    mockModule("@/features/chat/ChatStateAdapter", () => ({
      useChatStateAdapter: () => adapter,
    }));
    mockModule("@/context/AppShellContext", () => ({
      useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
    }));
    mockModule("@/hooks/useChatWorkspaces", () => ({
      useChatWorkspaces: () => ({ workspaces: [], error: "" }),
    }));
    mockModule("@/hooks/useAuthStatus", () => ({
      useAuthStatus: () => ({ authenticated: true, loading: false, user: null }),
    }));
    mockModule("@/features/capabilities/useCapabilityCatalog", () => ({
      useCapabilityCatalog: () => ({
        capabilities: [],
        visibleCapabilities: [],
        isLoading: false,
        error: null,
      }),
    }));
    mockModule("next/dynamic", () => ({
      default: () => () => null,
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: (props: { pinned?: boolean }) => (
        <div
          data-testid="mock-composer"
          data-pinned={String(Boolean(props.pinned))}
        />
      ),
    }));

    const { default: ChatLayout } = await import("@/app/(workspace)/chat/layout");
    const { default: ChatPage } = await import("@/app/(workspace)/chat/page");
    const { default: ChatSessionPage } = await import(
      "@/app/(workspace)/chat/[sessionId]/page"
    );

    const routerStub = {
      bfcacheId: "test",
      back: vi.fn(),
      forward: vi.fn(),
      refresh: vi.fn(),
      push: vi.fn(),
      replace: vi.fn(),
      prefetch: vi.fn(),
    };

    const renderWithNextContexts = (
      pathname: string,
      params: Record<string, string | string[]>,
      child: React.ReactNode,
    ) => (
      <AppRouterContext.Provider value={routerStub}>
        <PathnameContext.Provider value={pathname}>
          <PathParamsContext.Provider value={params}>
            <SearchParamsContext.Provider value={new URLSearchParams("")}>
              <ChatLayout>{child}</ChatLayout>
            </SearchParamsContext.Provider>
          </PathParamsContext.Provider>
        </PathnameContext.Provider>
      </AppRouterContext.Provider>
    );

    const view = render(renderWithNextContexts("/chat", {}, <ChatPage />));
    await act(async () => {});
    const composerEl = view.getByTestId("mock-composer");
    expect(adapter.loadSession).not.toHaveBeenCalled();

    await act(async () => {
      view.rerender(
        renderWithNextContexts(
          "/chat/real-route-42",
          { sessionId: "real-route-42" },
          <ChatSessionPage />,
        ),
      );
    });
    expect(view.getByTestId("mock-composer")).toBe(composerEl);
    expect(adapter.loadSession).toHaveBeenCalledWith(
      "real-route-42",
      expect.anything(),
    );

    await act(async () => {
      view.rerender(renderWithNextContexts("/chat", {}, <ChatPage />));
    });
    expect(view.getByTestId("mock-composer")).toBe(composerEl);
    expect(adapter.newSession).toHaveBeenCalled();

    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    view.unmount();
  });

  it("scrolls to bottom on cached session switch and does not yank if user scrolls up before revalidate settles", async () => {
    vi.resetModules();

    const React = await import("react");
    const sessionAMessages = [
      { id: 1, role: "user", content: "Session A question", parentMessageId: null },
      { id: 2, role: "assistant", content: "Session A answer", parentMessageId: 1 },
    ];
    const sessionBMessages = [
      { id: 10, role: "user", content: "Session B question", parentMessageId: null },
      { id: 11, role: "assistant", content: "Session B answer", parentMessageId: 10 },
    ];
    const sessionBRefreshedMessages = [
      ...sessionBMessages,
      { id: 12, role: "assistant", content: "Session B revalidated", parentMessageId: 11 },
    ];

    let currentState = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
      messages: sessionAMessages as ChatState["messages"],
    }).state;
    const listeners = new Set<() => void>();
    const setSnapshot = (next: ChatState) => {
      currentState = next;
      listeners.forEach((listener) => listener());
    };

    let routeSessionId: string | null = "session-a";
    let resolveRevalidate!: (value: unknown[]) => void;

    const showCachedSession = vi.fn((sid: string) => {
      if (sid === "session-b") {
        setSnapshot({
          ...currentState,
          sessionId: "session-b",
          sessionKey: "session:session-b",
          messages: sessionBMessages as ChatState["messages"],
        } as ChatState);
        return true;
      }
      return false;
    });

    const loadSession = vi.fn((sid: string) => {
      if (sid === "session-b") {
        return new Promise<unknown[]>((resolve) => {
          resolveRevalidate = resolve;
        });
      }
      setSnapshot({
        ...currentState,
        sessionId: sid,
        sessionKey: `session:${sid}`,
        messages: sessionAMessages as ChatState["messages"],
      } as ChatState);
      return Promise.resolve([]);
    });

    mockModule("@/features/chat/ChatStateAdapter", () => ({
      useChatStateAdapter: () => {
        const state = React.useSyncExternalStore(
          (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
          },
          () => currentState,
          () => currentState,
        );
        return {
          ...makeAdapter(),
          state,
          showCachedSession,
          loadSession,
        };
      },
    }));
    mockModule("@/features/chat/controllers/useChatRouteSession", () => ({
      useChatRouteSession: () => ({
        sessionId: routeSessionId,
        router: { push: vi.fn(), replace: vi.fn() },
      }),
    }));
    mockModule("next/navigation", async (importOriginal) => {
      const actual = await importOriginal<typeof import("next/navigation")>();
      return {
        ...actual,
        useParams: () => (routeSessionId ? { sessionId: routeSessionId } : {}),
        useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
        useSearchParams: () => new URLSearchParams(""),
      };
    });
    mockModule("@/context/AppShellContext", () => ({
      useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
    }));
    mockModule("@/hooks/useChatWorkspaces", () => ({
      useChatWorkspaces: () => ({ workspaces: [], error: "" }),
    }));
    mockModule("@/hooks/useAuthStatus", () => ({
      useAuthStatus: () => ({ authenticated: true, loading: false, user: null }),
    }));
    mockModule("@/features/capabilities/useCapabilityCatalog", () => ({
      useCapabilityCatalog: () => ({
        capabilities: [],
        visibleCapabilities: [],
        isLoading: false,
        error: null,
      }),
    }));
    mockModule("next/dynamic", () => ({
      default: () => () => null,
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: () => <div data-testid="mock-composer" />,
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );
    const view = render(<ChatWorkspace />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 40));
    });

    const scrollRoot = view.container.querySelector(
      '[data-chat-scroll-root="true"]',
    ) as HTMLDivElement;
    expect(scrollRoot).not.toBeNull();
    Object.defineProperty(scrollRoot, "scrollHeight", {
      configurable: true,
      value: 2000,
    });
    Object.defineProperty(scrollRoot, "clientHeight", {
      configurable: true,
      value: 500,
    });

    // Reader scrolls up inside session A.
    act(() => {
      scrollRoot.scrollTop = 200;
      fireEvent.scroll(scrollRoot);
    });
    expect(scrollRoot.scrollTop).toBe(200);

    // (a) Switch to cached session B: must arm auto-scroll and land at the bottom.
    routeSessionId = "session-b";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(showCachedSession).toHaveBeenCalledWith("session-b");
    expect(scrollRoot.scrollTop).toBe(2000);

    // (b) Reader scrolls up inside session B before background revalidate settles.
    act(() => {
      scrollRoot.scrollTop = 300;
      fireEvent.scroll(scrollRoot);
    });
    expect(scrollRoot.scrollTop).toBe(300);

    await act(async () => {
      setSnapshot({
        ...currentState,
        messages: sessionBRefreshedMessages as ChatState["messages"],
      } as ChatState);
      resolveRevalidate([]);
      await new Promise((r) => setTimeout(r, 40));
    });

    expect(scrollRoot.scrollTop).toBe(300);
    view.unmount();
  });
});
