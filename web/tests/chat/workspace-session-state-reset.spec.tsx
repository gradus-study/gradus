// MIT-licensed project file (not derived from DeepTutor sources).
// Returning to a draft reapplies launch intent and resets conversation-scoped page state.
import { ChatState } from "@/features/chat/ChatStateAdapter";
import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanupSessionSwitch, makeAdapter, mockCommonDeps, mockDynamicPanels, mockModule, setupSessionSwitch } from "./helpers/workspace-session-switch";

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupSessionSwitch);
  afterEach(cleanupSessionSwitch);

  it("re-applies ?agent and launch intent (?capability, ?tool) when navigating from /chat/<id> back to /chat while mounted", async () => {
    vi.resetModules();

    const React = await import("react");
    let currentState = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
      activeCapability: "chat",
    }).state;
    const listeners = new Set<() => void>();
    const setSnapshot = (next: ChatState) => {
      currentState = next;
      listeners.forEach((listener) => listener());
    };

    let routeSessionId: string | null = "session-a";
    let routeSearch = "";
    let draftCounter = 0;

    const setCapability = vi.fn((cap: string) => {
      setSnapshot({ ...currentState, activeCapability: cap } as ChatState);
    });
    const setKBs = vi.fn((kbs: string[]) => {
      setSnapshot({ ...currentState, knowledgeBases: kbs } as ChatState);
    });
    const setTools = vi.fn((tools: string[]) => {
      setSnapshot({ ...currentState, enabledTools: tools } as ChatState);
    });
    const newSession = vi.fn(() => {
      draftCounter += 1;
      const key = `draft:${draftCounter}`;
      setSnapshot({
        ...currentState,
        sessionId: null,
        sessionKey: key,
        activeCapability: "chat",
        enabledTools: [],
        knowledgeBases: [],
        messages: [],
      } as ChatState);
      return key;
    });

    mockModule("@/features/knowledge/api/catalog", () => ({
      listKnowledgeBases: vi.fn(async () => [
        { name: "agent-alpha", metadata: { type: "subagent" } },
      ]),
    }));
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
          setCapability,
          setKBs,
          setTools,
          newSession,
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
        useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
        useSearchParams: () => new URLSearchParams(routeSearch),
      };
    });
    mockModule("next/dynamic", () => ({
      default: () => () => null,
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
        capabilities: [
          { value: "chat", label: "Chat" },
          { value: "deep_research", label: "Research" },
        ],
        visibleCapabilities: [
          { value: "chat", label: "Chat" },
          { value: "deep_research", label: "Research" },
        ],
        isLoading: false,
        error: null,
      }),
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: () => <div data-testid="mock-composer" />,
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);
    await waitFor(() => {
      expect(setCapability).not.toHaveBeenCalled();
    });

    // Navigate from /chat/session-a -> /chat?capability=deep_research&agent=agent-alpha
    routeSessionId = null;
    routeSearch = "capability=deep_research&agent=agent-alpha";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    await waitFor(() => {
      expect(setCapability).toHaveBeenCalledWith("deep_research");
      expect(setKBs).toHaveBeenCalledWith(["agent-alpha"]);
    });

    // Navigate to another launch query with ?tool=web_search
    routeSearch = "tool=web_search";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    await waitFor(() => {
      expect(setTools).toHaveBeenCalledWith(["web_search"]);
    });

    view.unmount();
  });

  it("resets per-session attachments, references, and capabilityConfigConfirmed across session switches without leaking into the next session's localStorage key", async () => {
    vi.resetModules();

    const adapter = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
      activeCapability: "deep_research",
    });
    let routeSessionId: string | null = "session-a";

    mockCommonDeps({
      useAdapter: () => adapter,
      getRouteSessionId: () => routeSessionId,
      uiLayout: "tm",
      capabilities: [{ value: "deep_research", label: "Quiz" }],
    });
    mockDynamicPanels();
    mockModule("@/components/chat/home/LazySessionViewerPanel", () => ({
      default: function MockSessionViewerPanel(props: {
        configSection?: React.ReactNode;
      }) {
        return <div data-testid="mock-viewer-panel">{props.configSection}</div>;
      },
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: function MockChatComposer(props: {
        attachments: unknown[];
        selectedQuestionEntries: unknown[];
        capabilityConfigConfirmed: boolean;
        onAddFiles: (files: File[]) => Promise<void> | void;
      }) {
        return (
          <div
            data-testid="mock-composer"
            data-attachments={String(props.attachments.length)}
            data-questions={String(props.selectedQuestionEntries.length)}
            data-confirmed={String(props.capabilityConfigConfirmed)}
          >
            <button
              type="button"
              data-testid="add-file"
              onClick={() =>
                void props.onAddFiles([new File(["hello"], "notes.txt", { type: "text/plain" })])
              }
            >
              Add File
            </button>
          </div>
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);

    await waitFor(
      () => {
        expect(view.getByTestId("apply-question")).toBeTruthy();
        expect(view.getByTestId("confirm-cap-config")).toBeTruthy();
      },
      { timeout: 5000 },
    );

    await act(async () => {
      fireEvent.click(view.getByTestId("add-file"));
      fireEvent.click(view.getByTestId("apply-question"));
      fireEvent.click(view.getByTestId("confirm-cap-config"));
    });

    const composer = view.getByTestId("mock-composer");
    await waitFor(() => {
      expect(composer.getAttribute("data-attachments")).toBe("1");
      expect(composer.getAttribute("data-questions")).toBe("1");
      expect(composer.getAttribute("data-confirmed")).toBe("true");
    });

    routeSessionId = "session-b";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    await waitFor(() => {
      expect(composer.getAttribute("data-attachments")).toBe("0");
      expect(composer.getAttribute("data-questions")).toBe("0");
      expect(composer.getAttribute("data-confirmed")).toBe("false");
    });

    const savedForB = window.localStorage.getItem("dt:chat:capability-config:session-b");
    expect(savedForB).not.toBeNull();
    expect(JSON.parse(savedForB as string).capabilityConfigConfirmed).toBe(false);

    view.unmount();
  });

  it("does not redirect back to the previous session when switching from /chat/<id> to /chat with snapshot reducer state, and redirects once a new session id is assigned", async () => {
    vi.resetModules();

    const React = await import("react");
    const replace = vi.fn();
    let currentState: ChatState = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
    }).state;
    const listeners = new Set<() => void>();
    const setSnapshot = (next: ChatState) => {
      currentState = next;
      listeners.forEach((listener) => listener());
    };
    let routeSessionId: string | null = "session-a";

    const newSessionSpy = vi.fn(() => {
      setSnapshot({
        ...currentState,
        sessionId: null,
        sessionKey: "draft:general",
        messages: [],
      } as ChatState);
      return "draft:general";
    });

    mockCommonDeps({
      useAdapter: () => {
        const state = React.useSyncExternalStore(
          (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
          },
          () => currentState,
          () => currentState,
        );
        return { ...makeAdapter(), state, newSession: newSessionSpy };
      },
      getRouteSessionId: () => routeSessionId,
      replace,
    });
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

    routeSessionId = null;
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });
    expect(newSessionSpy).toHaveBeenCalledTimes(1);
    expect(replace).not.toHaveBeenCalled();
    expect(currentState.sessionId).toBeNull();

    await act(async () => {
      setSnapshot({
        ...currentState,
        sessionId: "session-a",
        sessionKey: "draft:general",
      } as ChatState);
    });
    expect(replace).toHaveBeenCalledWith(
      expect.stringMatching(/^\/chat\/session-a(\?|$)/),
      { scroll: false },
    );

    view.unmount();
  });

  it("closes composeTab, resets per-session state on sessionKey change, and drops stale async file attachments after switching sessions", async () => {
    vi.resetModules();

    const React = await import("react");
    const closeComposeTab = vi.fn();
    let resolveFileAttachment!: (att: {
      type: "file";
      filename: string;
      base64: string;
      size: number;
      mimeType?: string;
    }) => void;
    const pendingFile = new File(["hello"], "slow.txt", { type: "text/plain" });

    mockModule("@/features/chat/controllers/pending-attachments", async (importOriginal) => {
      const actual = await importOriginal<
        typeof import("@/features/chat/controllers/pending-attachments")
      >();
      return {
        ...actual,
        fileToPendingAttachment: () =>
          new Promise((resolve) => {
            resolveFileAttachment = resolve;
          }),
      };
    });

    let currentState = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
    }).state;
    let setHookState: ((next: ChatState) => void) | null = null;
    let routeSessionId: string | null = "session-a";

    mockCommonDeps({
      useAdapter: () => {
        const [state, setState] = React.useState<ChatState>(currentState);
        setHookState = (next) => {
          currentState = next;
          setState(next);
        };
        const base = makeAdapter();
        return {
          ...base,
          state,
          loadSession: vi.fn(async (id: string) => {
            const next = {
              ...currentState,
              sessionId: id,
              sessionKey: `session:${id}`,
            } as ChatState;
            setHookState?.(next);
            return [];
          }),
        };
      },
      getRouteSessionId: () => routeSessionId,
    });
    mockModule("next/dynamic", () => ({
      default: () => () => null,
    }));
    mockModule("@/components/chat/home/LazySessionViewerPanel", async () => {
      const ReactInner = await import("react");
      return {
        default: ReactInner.forwardRef(function MockViewerPanel(
          props: {
            onComposeTabStateChange?: (state: {
              open: boolean;
              owner: string | null;
              active: boolean;
            }) => void;
          },
          ref: React.Ref<{ closeComposeTab: () => void; openComposeTab: () => void }>,
        ) {
          ReactInner.useImperativeHandle(ref, () => ({
            openComposeTab: () =>
              props.onComposeTabStateChange?.({ open: true, owner: "main", active: true }),
            closeComposeTab: () => {
              closeComposeTab();
              props.onComposeTabStateChange?.({ open: false, owner: null, active: false });
            },
          }));
          return (
            <button
              type="button"
              data-testid="open-compose-tab"
              onClick={() =>
                props.onComposeTabStateChange?.({ open: true, owner: "main", active: true })
              }
            >
              Open Compose
            </button>
          );
        }),
      };
    });
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: function MockChatComposer(props: {
        attachments: unknown[];
        composeTab?: { open: boolean };
        onAddFiles: (files: File[]) => Promise<void> | void;
      }) {
        return (
          <div
            data-testid="mock-composer"
            data-attachments={String(props.attachments.length)}
            data-compose-open={String(Boolean(props.composeTab?.open))}
          >
            <button
              type="button"
              data-testid="add-slow-file"
              onClick={() => void props.onAddFiles([pendingFile])}
            >
              Add Slow File
            </button>
          </div>
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");

    await act(async () => {
      fireEvent.click(view.getByTestId("open-compose-tab"));
      fireEvent.click(view.getByTestId("add-slow-file"));
    });
    expect(composer.getAttribute("data-compose-open")).toBe("true");

    routeSessionId = "session-b";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    expect(closeComposeTab).toHaveBeenCalled();
    expect(composer.getAttribute("data-compose-open")).toBe("false");

    await act(async () => {
      resolveFileAttachment({
        type: "file",
        filename: "slow.txt",
        base64: "aGVsbG8=",
        size: 5,
        mimeType: "text/plain",
      });
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(composer.getAttribute("data-attachments")).toBe("0");

    view.unmount();
  });
});
