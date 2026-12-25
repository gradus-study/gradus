import { useEffect } from "react";
import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import type { ChatState } from "@/features/chat/ChatStateAdapter";
// Compile the page before the first test, whose time limit is for behaviour. Every test
// still evaluates its own copy.
import "@/app/(workspace)/chat/layout";

initI18n("en");

function makeAdapter(overrides?: Partial<ChatState>) {
  const state = {
    sessionKey: "draft:general",
    sessionId: null,
    sessionTitle: "",
    workspaceId: null,
    workspaceMode: "chat",
    activeCapability: "chat",
    enabledTools: [],
    knowledgeBases: [],
    llmSelection: null,
    personaSelection: "",
    answerBy: null,
    resourceSelection: { skills: [], mcpServers: [] },
    createTarget: null,
    language: "en",
    messages: [],
    selectedBranches: {},
    isStreaming: false,
    status: "idle",
    lastTurnFailed: false,
    submissionFailed: false,
    submissionNotSaved: false,
    submissionNeedsReview: false,
    queuedMessages: [],
    courseProposalUpdates: [],
    masteryPathId: null,
    masterySessionMode: null,
    ...overrides,
  } as unknown as ChatState;

  return {
    state,
    setTools: vi.fn(),
    setCapability: vi.fn(),
    setCreateTarget: vi.fn(),
    configureSession: vi.fn(),
    setKBs: vi.fn(),
    setLLMSelection: vi.fn(),
    setPersonaSelection: vi.fn(),
    setAnswerBy: vi.fn(),
    setResourceSelection: vi.fn(),
    sendMessage: vi.fn(),
    queueMessage: vi.fn(),
    withdrawQueuedMessage: vi.fn(),
    cancelStreamingTurn: vi.fn(),
    submitUserReply: vi.fn(async () => true),
    regenerateLastMessage: vi.fn(),
    resendLastMessage: vi.fn(),
    deleteTurn: vi.fn(async () => ({ detachedThreadIds: [], deletedMessageIds: [] })),
    editMessage: vi.fn(),
    switchBranch: vi.fn(),
    newSession: vi.fn(() => {
      state.sessionId = null;
      state.sessionKey = "draft:general";
      state.messages = [];
      return "draft:general";
    }),
    loadSession: vi.fn(async (id: string) => {
      state.sessionId = id;
      state.sessionKey = `session:${id}`;
      return [];
    }),
    showCachedSession: vi.fn(() => false),
    loadMessageTrace: vi.fn(async () => undefined),
    releaseMessageTrace: vi.fn(),
    renameSessionTitle: vi.fn(async () => undefined),
    setMasteryPathId: vi.fn(),
  };
}

describe("ChatWorkspace persistent session switching", () => {
  const activeMocks = new Set<string>();

  function mockModule(id: string, factory: Parameters<typeof vi.doMock>[1]) {
    activeMocks.add(id);
    vi.doMock(id, factory);
  }

  function mockDynamicPanels() {
    mockModule("next/dynamic", () => ({
      default: () => {
        return function DynamicPanelStub(props: {
          confirmed?: boolean;
          onConfirm?: () => void;
          initialSelected?: unknown;
          currentSessionId?: unknown;
          onApply?: (items: unknown[]) => void;
        }) {
          if (typeof props.onConfirm === "function") {
            return (
              <button
                type="button"
                data-testid="confirm-cap-config"
                data-confirmed={String(Boolean(props.confirmed))}
                onClick={props.onConfirm}
              >
                Confirm
              </button>
            );
          }
          if (typeof props.onApply === "function" && "initialSelected" in props) {
            return (
              <button
                type="button"
                data-testid="apply-question"
                onClick={() => props.onApply?.([{ id: "q-1", question: "What is 2+2?" }])}
              >
                Apply Question
              </button>
            );
          }
          return null;
        };
      },
    }));
  }

  function mockCommonDeps(options: {
    useAdapter: () => ReturnType<typeof makeAdapter>;
    getPathname?: () => string;
    getSearchParams?: () => URLSearchParams;
    replace?: ReturnType<typeof vi.fn>;
    useRealRouteSession?: boolean;
    getRouteSessionId?: () => string | null;
    uiLayout?: "classic" | "tm";
    capabilities?: Array<{ value: string; label: string }>;
  }) {
    const replace = options.replace ?? vi.fn();
    mockModule("@/features/chat/ChatStateAdapter", () => ({
      useChatStateAdapter: options.useAdapter,
    }));
    if (!options.useRealRouteSession) {
      mockModule("@/features/chat/controllers/useChatRouteSession", () => ({
        useChatRouteSession: () => ({
          sessionId: options.getRouteSessionId?.() ?? null,
          router: { push: vi.fn(), replace },
        }),
      }));
    }
    mockModule("next/navigation", async (importOriginal) => {
      const actual = await importOriginal<typeof import("next/navigation")>();
      return {
        ...actual,
        usePathname: () => options.getPathname?.() ?? "/chat",
        useRouter: () => ({ push: vi.fn(), replace }),
        useSearchParams: () => options.getSearchParams?.() ?? new URLSearchParams(""),
      };
    });
    if (options.uiLayout) {
      mockModule("@/hooks/useUiLayout", () => ({
        useUiLayout: () => options.uiLayout,
      }));
    }
    mockModule("@/context/AppShellContext", () => ({
      useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
    }));
    mockModule("@/hooks/useChatWorkspaces", () => ({
      useChatWorkspaces: () => ({ workspaces: [], error: "" }),
    }));
    mockModule("@/hooks/useAuthStatus", () => ({
      useAuthStatus: () => ({ authenticated: true, loading: false, user: null }),
    }));
    const caps = options.capabilities ?? [];
    mockModule("@/features/capabilities/useCapabilityCatalog", () => ({
      useCapabilityCatalog: () => ({
        capabilities: caps,
        visibleCapabilities: caps,
        isLoading: false,
        error: null,
      }),
    }));
  }

  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(async () => {
    // Vitest applies queued mocks when a module is imported. An import left over from this
    // test would replay the queue beside the next test's own import and, for a moment,
    // remove the mocks that are in use: some modules then get the real dependency.
    await vi.dynamicImportSettled();
    for (const mod of activeMocks) {
      vi.doUnmock(mod);
    }
    activeMocks.clear();
    vi.resetModules();
  });

  it("updates ChatWorkspace via real ChatLayout and useChatRouteSession when the address changes", async () => {
    vi.resetModules();

    let pathname = "/chat";
    const adapter = makeAdapter({
      sessionId: null,
      sessionKey: "draft:general",
    });

    mockCommonDeps({
      useAdapter: () => adapter,
      getPathname: () => pathname,
      useRealRouteSession: true,
    });
    mockModule("next/dynamic", () => ({
      default: () => () => null,
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: (props: { pinned?: boolean }) => (
        <div data-testid="mock-composer" data-pinned={String(Boolean(props.pinned))} />
      ),
    }));

    const { default: ChatLayout } = await import("@/app/(workspace)/chat/layout");
    const { default: ChatPage } = await import("@/app/(workspace)/chat/page");
    const { default: ChatSessionPage } = await import(
      "@/app/(workspace)/chat/[sessionId]/page"
    );

    const view = render(
      <ChatLayout>
        <ChatPage />
      </ChatLayout>,
    );
    expect(adapter.loadSession).not.toHaveBeenCalled();

    pathname = "/chat/real-route-42";
    await act(async () => {
      view.rerender(
        <ChatLayout>
          <ChatSessionPage />
        </ChatLayout>,
      );
    });
    expect(adapter.loadSession).toHaveBeenCalledWith("real-route-42", expect.anything());

    pathname = "/chat";
    await act(async () => {
      view.rerender(
        <ChatLayout>
          <ChatPage />
        </ChatLayout>,
      );
    });
    expect(adapter.newSession).toHaveBeenCalled();
    view.unmount();
  });

  it.each([
    ["counts a message the composer sends as saving what was chosen", false],
    ["does not count one that waits for the running reply", true],
  ])("%s", async (_, isStreaming) => {
    vi.resetModules();
    const adapter = makeAdapter({ isStreaming });
    const messageSent = vi.fn();
    let send: ((content: string) => Promise<void>) | undefined;
    mockCommonDeps({ useAdapter: () => adapter });
    mockModule("next/dynamic", () => ({ default: () => () => null }));
    mockModule("@/features/chat/controllers/useFreshPage", () => ({
      useFreshPage: () => ({ messageSent }),
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({
      default: function Composer({ onSend }: { onSend: typeof send }) {
        useEffect(() => {
          send = onSend;
        });
        return null;
      },
    }));
    const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");
    const view = render(<ChatWorkspace />);
    await act(async () => send?.("why?"));
    expect(isStreaming ? adapter.queueMessage : adapter.sendMessage).toHaveBeenCalledTimes(1);
    expect(messageSent).toHaveBeenCalledTimes(isStreaming ? 0 : 1);
    view.unmount();
  });

  it("names one conversation to the side panel before and after it loads", async () => {
    // A changing key makes the panel stash its tabs and drop the reader that
    // the address restored.
    vi.resetModules();
    const adapter = makeAdapter();
    adapter.loadSession = vi.fn(() => new Promise<never[]>(() => {}));
    const keys: unknown[] = [];
    mockCommonDeps({
      useAdapter: () => adapter,
      getRouteSessionId: () => "s1",
      getPathname: () => "/chat/s1",
    });
    mockModule("@/components/chat/home/LazySessionViewerPanel", () => ({
      default: ({ sessionKey }: { sessionKey: string }) => {
        keys.push(sessionKey);
        return null;
      },
    }));
    mockModule("@/components/chat/home/ChatComposer", () => ({ default: () => null }));
    // The other panels load on demand; none matters here.
    mockModule("next/dynamic", () => ({ default: () => () => null }));
    const { default: ChatWorkspace } = await import("@/features/chat/components/ChatWorkspace");

    const view = render(<ChatWorkspace />);
    // The adapter keys a loaded conversation by its id.
    Object.assign(adapter.state, { sessionId: "s1", sessionKey: "s1" });
    await act(async () => view.rerender(<ChatWorkspace />));

    expect(new Set(keys)).toEqual(new Set(["s1"]));
    view.unmount();
  });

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

  it("preserves composeTab, replyAnnouncement, and end-of-turn announcement when draft:general is promoted via BIND_SERVER_SESSION, and resets only on a real conversation switch", async () => {
    vi.resetModules();

    const React = await import("react");
    const closeComposeTab = vi.fn();
    let currentState = makeAdapter({
      sessionId: null,
      sessionKey: "draft:general",
      isStreaming: false,
    }).state;
    const listeners = new Set<() => void>();
    const setSnapshot = (next: ChatState) => {
      currentState = next;
      listeners.forEach((listener) => listener());
    };
    let routeSessionId: string | null = null;
    const replace = vi.fn((url: string) => {
      const match = /^\/chat\/([^?]+)/.exec(url);
      if (match) routeSessionId = decodeURIComponent(match[1]);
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
        return {
          ...makeAdapter(),
          state,
          newSession: vi.fn(() => {
            setSnapshot({
              ...currentState,
              sessionId: null,
              sessionKey: "draft:general",
              boundFromKey: null,
              messages: [],
              isStreaming: false,
            } as ChatState);
            return "draft:general";
          }),
        };
      },
      getRouteSessionId: () => routeSessionId,
      replace,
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
      default: function MockChatComposer(props: { composeTab?: { open: boolean } }) {
        return (
          <div
            data-testid="mock-composer"
            data-compose-open={String(Boolean(props.composeTab?.open))}
          />
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");
    const status = view.getByRole("status");

    await act(async () => {
      fireEvent.click(view.getByTestId("open-compose-tab"));
    });
    expect(composer.getAttribute("data-compose-open")).toBe("true");

    await act(async () => {
      setSnapshot({ ...currentState, isStreaming: true } as ChatState);
    });
    expect(status.textContent).toBe("Generating…");

    await act(async () => {
      setSnapshot({
        ...currentState,
        sessionId: "srv-1",
        sessionKey: "srv-1",
        boundFromKey: "draft:general",
        isStreaming: true,
      } as ChatState);
    });
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    expect(closeComposeTab).not.toHaveBeenCalled();
    expect(composer.getAttribute("data-compose-open")).toBe("true");
    expect(status.textContent).toBe("Generating…");

    await act(async () => {
      setSnapshot({ ...currentState, isStreaming: false } as ChatState);
    });
    expect(status.textContent).toBe("Reply complete");

    routeSessionId = null;
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });
    expect(closeComposeTab).toHaveBeenCalled();
    expect(composer.getAttribute("data-compose-open")).toBe("false");
    expect(status.textContent).toBe("");

    view.unmount();
  });

  it("restores configured subagentBudget default and rotates welcomeGreeting when switching conversations", async () => {
    vi.resetModules();

    let currentHour = 9;
    const hoursSpy = vi.spyOn(Date.prototype, "getHours").mockImplementation(() => currentHour);
    const randomSpy = vi.spyOn(Math, "random").mockReturnValue(0);

    try {
      const React = await import("react");
      let currentState = makeAdapter({
        sessionId: null,
        sessionKey: "draft:general",
      }).state;
      const listeners = new Set<() => void>();
      const setSnapshot = (next: ChatState) => {
        currentState = next;
        listeners.forEach((listener) => listener());
      };
      let routeSessionId: string | null = null;

      mockModule("@/lib/subagents-api", async (importOriginal) => {
        const actual = await importOriginal<typeof import("@/lib/subagents-api")>();
        return {
          ...actual,
          getSubagentSettings: vi.fn(async () => ({ consult_budget: 2 })),
        };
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
          return {
            ...makeAdapter(),
            state,
            newSession: vi.fn(() => {
              setSnapshot({
                ...currentState,
                sessionId: null,
                sessionKey: "draft:general",
                boundFromKey: null,
                messages: [],
              } as ChatState);
              return "draft:general";
            }),
          };
        },
        getRouteSessionId: () => routeSessionId,
        uiLayout: "classic",
      });
      mockModule("next/dynamic", () => ({
        default: () => () => null,
      }));
      mockModule("@/components/chat/home/ChatComposer", () => ({
        default: function MockChatComposer(props: {
          subagentBudget: number | null;
          onSubagentBudgetChange: (next: number | null) => void;
        }) {
          return (
            <div
              data-testid="mock-composer"
              data-subagent-budget={String(props.subagentBudget)}
            >
              <button
                type="button"
                data-testid="set-budget"
                onClick={() => props.onSubagentBudgetChange(3)}
              >
                Set Budget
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

      expect(view.getByRole("heading", { level: 1 }).textContent).toBe("Good morning.");
      await waitFor(() => {
        expect(composer.getAttribute("data-subagent-budget")).toBe("2");
      });

      await act(async () => {
        fireEvent.click(view.getByTestId("set-budget"));
      });
      expect(composer.getAttribute("data-subagent-budget")).toBe("3");

      currentHour = 20;
      routeSessionId = "session-b";
      await act(async () => {
        view.rerender(<ChatWorkspace />);
      });
      await waitFor(() => {
        expect(composer.getAttribute("data-subagent-budget")).toBe("2");
        expect(view.getByRole("heading", { level: 1 }).textContent).toBe("Good evening.");
      });

      view.unmount();
    } finally {
      hoursSpy.mockRestore();
      randomSpy.mockRestore();
    }
  });

  it("keeps viewerPanelOpen open across conversation switches when dt:chat:viewer-panel preference is 1 without writing to storage", async () => {
    vi.resetModules();
    window.localStorage.setItem("dt:chat:viewer-panel", "1");

    const adapter = makeAdapter({
      sessionId: "session-a",
      sessionKey: "session:session-a",
    });
    let routeSessionId: string | null = "session-a";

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

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);
    await waitFor(() => {
      expect(
        view.container.querySelector("[data-viewer-open]")?.getAttribute("data-viewer-open"),
      ).toBe("true");
    });

    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");
    try {
      routeSessionId = "session-b";
      await act(async () => {
        view.rerender(<ChatWorkspace />);
      });

      await waitFor(() => {
        expect(
          view.container.querySelector("[data-viewer-open]")?.getAttribute("data-viewer-open"),
        ).toBe("true");
      });
      expect(window.localStorage.getItem("dt:chat:viewer-panel")).toBe("1");
      expect(setItemSpy).not.toHaveBeenCalledWith("dt:chat:viewer-panel", expect.anything());
    } finally {
      setItemSpy.mockRestore();
      view.unmount();
    }
  });

  it("preserves confirmed draft capability config on draft promotion even when localStorage already has an older record for the assigned sessionId", async () => {
    vi.resetModules();

    window.localStorage.setItem(
      "dt:chat:capability-config:session-reused",
      JSON.stringify({ capabilityConfigConfirmed: false }),
    );

    const React = await import("react");
    let currentState = makeAdapter({
      sessionId: null,
      sessionKey: "draft:general",
      activeCapability: "deep_research",
    }).state;
    const listeners = new Set<() => void>();
    const setSnapshot = (next: ChatState) => {
      currentState = next;
      listeners.forEach((listener) => listener());
    };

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
        return { ...makeAdapter(), state };
      },
      getRouteSessionId: () => null,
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
        capabilityConfigConfirmed: boolean;
      }) {
        return (
          <div
            data-testid="mock-composer"
            data-confirmed={String(props.capabilityConfigConfirmed)}
          />
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );
    const view = render(<ChatWorkspace />);

    await waitFor(() => {
      expect(view.getByTestId("confirm-cap-config")).toBeTruthy();
    });
    await act(async () => {
      fireEvent.click(view.getByTestId("confirm-cap-config"));
    });
    const composer = view.getByTestId("mock-composer");
    expect(composer.getAttribute("data-confirmed")).toBe("true");

    await act(async () => {
      setSnapshot({
        ...currentState,
        sessionId: "session-reused",
        sessionKey: "session-reused",
        boundFromKey: "draft:general",
      } as ChatState);
    });

    expect(composer.getAttribute("data-confirmed")).toBe("true");
    await waitFor(() => {
      const saved = window.localStorage.getItem("dt:chat:capability-config:session-reused");
      expect(saved).not.toBeNull();
      expect(JSON.parse(saved as string).capabilityConfigConfirmed).toBe(true);
    });
    view.unmount();
  });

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
