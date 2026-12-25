import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import type { ChatState } from "@/features/chat/ChatStateAdapter";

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

describe("composer height and switch stability", () => {
  const activeMocks = new Set<string>();

  function mockModule(id: string, factory: Parameters<typeof vi.doMock>[1]) {
    activeMocks.add(id);
    vi.doMock(id, factory);
  }

  function mockWorkspaceShell(options: {
    getAdapter: () => ReturnType<typeof makeAdapter>;
    getRouteSessionId: () => string | null;
  }) {
    mockModule("@/features/chat/ChatStateAdapter", () => ({
      useChatStateAdapter: options.getAdapter,
    }));
    mockModule("@/features/chat/controllers/useChatRouteSession", () => ({
      useChatRouteSession: () => ({
        sessionId: options.getRouteSessionId(),
        router: { push: vi.fn(), replace: vi.fn() },
      }),
    }));
    mockModule("next/navigation", async (importOriginal) => {
      const actual = await importOriginal<typeof import("next/navigation")>();
      return {
        ...actual,
        useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
        useSearchParams: () => new URLSearchParams(""),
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
        capabilities: [],
        visibleCapabilities: [],
        isLoading: false,
        error: null,
      }),
    }));
  }

  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(async () => {
    const { clearOpeningChatSession } = await import("@/lib/chat-opening");
    clearOpeningChatSession();
    // An import left over from this test would disturb the next test's mocks.
    await vi.dynamicImportSettled();
    for (const mod of activeMocks) {
      vi.doUnmock(mod);
    }
    activeMocks.clear();
    vi.resetModules();
  });

  it("mounts ChatWorkspace once in ChatLayout across /chat and /chat/[sessionId] page switches", async () => {
    vi.resetModules();
    let workspaceMountCount = 0;

    mockModule("@/features/chat/components/ChatWorkspace", async () => {
      const React = await import("react");
      return {
        default: function MockChatWorkspace() {
          React.useEffect(() => {
            workspaceMountCount += 1;
          }, []);
          return <div data-testid="layout-chat-workspace" />;
        },
      };
    });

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
    const initialNode = view.getByTestId("layout-chat-workspace");
    expect(workspaceMountCount).toBe(1);

    view.rerender(
      <ChatLayout>
        <ChatSessionPage />
      </ChatLayout>,
    );
    expect(workspaceMountCount).toBe(1);
    expect(view.getByTestId("layout-chat-workspace")).toBe(initialNode);
    view.unmount();
  });

  it("caches MarkdownEditorImpl in useLazyMarkdownEditor so subsequent mounts skip the textarea fallback", async () => {
    const { useLazyMarkdownEditor } = await import(
      "@/components/editor/useLazyMarkdownEditor"
    );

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
    const { default: MarkdownEditorImpl } = await import(
      "@/components/editor/MarkdownEditorImpl"
    );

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
    vi.resetModules();

    let resolveLoad!: (messages: never[]) => void;
    const loadPromise = new Promise<never[]>((resolve) => {
      resolveLoad = resolve;
    });

    const adapter = makeAdapter();
    adapter.loadSession = vi.fn(() => loadPromise);
    let routeSessionId: string | null = null;

    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => routeSessionId,
    });
    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        return (
          <div
            data-testid="mock-composer"
            data-has-messages={String(props.hasMessages)}
            data-docked={String(Boolean(props.docked))}
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");
    expect(composer.getAttribute("data-has-messages")).toBe("false");
    expect(composer.getAttribute("data-docked")).toBe("false");
    expect(composer.getAttribute("data-pinned")).toBe("false");
    expect((composer.nextElementSibling as HTMLElement | null)?.style.flexGrow).toBe("1.4");
    expect((composer.nextElementSibling as HTMLElement | null)?.style.transition).toBe(
      "flex-grow 650ms cubic-bezier(0.16, 1, 0.3, 1)",
    );

    routeSessionId = "existing-session-1";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    // Still pending loadSession: composer must already be pinned at the bottom
    // with docked=false so it keeps the thread max-w-[960px] box, and the
    // spacer transition is disabled during pinned/switch states.
    expect(composer.getAttribute("data-pinned")).toBe("true");
    expect(composer.getAttribute("data-docked")).toBe("false");
    expect(composer.getAttribute("data-has-messages")).toBe("false");
    expect((composer.nextElementSibling as HTMLElement | null)?.style.flexGrow).toBe("0");
    expect((composer.nextElementSibling as HTMLElement | null)?.style.transition).toBe("");

    await act(async () => {
      resolveLoad([]);
      await loadPromise;
    });
    view.unmount();
  });

  it("passes pinned=true (and docked=false) without mutating hasMessages while loading an existing session or showing a load failure", async () => {
    vi.resetModules();

    let rejectLoad!: (err: Error) => void;
    const loadPromise = new Promise<never[]>((_, reject) => {
      rejectLoad = reject;
    });

    const adapter = makeAdapter();
    adapter.loadSession = vi.fn(() => loadPromise);
    let routeSessionId: string | null = null;

    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => routeSessionId,
    });
    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        return (
          <div
            data-testid="mock-composer"
            data-has-messages={String(props.hasMessages)}
            data-docked={String(Boolean(props.docked))}
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");
    expect(composer.getAttribute("data-has-messages")).toBe("false");
    expect(composer.getAttribute("data-docked")).toBe("false");
    expect(composer.getAttribute("data-pinned")).toBe("false");

    routeSessionId = "existing-session-1";
    await act(async () => {
      view.rerender(<ChatWorkspace />);
    });

    expect(composer.getAttribute("data-pinned")).toBe("true");
    expect(composer.getAttribute("data-docked")).toBe("false");
    expect(composer.getAttribute("data-has-messages")).toBe("false");

    await act(async () => {
      rejectLoad(new Error("boom"));
      await loadPromise.catch(() => undefined);
    });

    expect(composer.getAttribute("data-pinned")).toBe("true");
    expect(composer.getAttribute("data-docked")).toBe("false");
    expect(composer.getAttribute("data-has-messages")).toBe("false");

    view.unmount();
  });

  it("gives ChatComposer identical width-related classes and styles in loading (pinned) and loaded (hasMessages) states", async () => {
    vi.resetModules();

    mockModule("react-i18next", () => ({
      useTranslation: () => ({ t: (key: string) => key }),
    }));
    mockModule("@/lib/workspace-drafts", () => ({
      currentWorkspaceDraftLocation: () => ({ workspaceId: "", pathname: "/chat" }),
      readWorkspaceDraft: vi.fn().mockResolvedValue(null),
      saveWorkspaceDraft: vi.fn().mockResolvedValue(undefined),
    }));

    const { MessageSquare } = await import("lucide-react");
    const { default: ChatComposer } = await import(
      "@/components/chat/home/ChatComposer"
    );
    const { createRef } = await import("react");

    const activeCap = {
      value: "",
      label: "Chat",
      description: "Flexible conversation with any tool",
      icon: MessageSquare,
      allowedTools: [],
    };

    const composerRef = createRef<HTMLDivElement>();
    const noopRef = { current: null };
    const dragCounter = { current: 0 };
    const noop = () => {};

    const baseProps = {
      composerRef,
      capMenuRef: noopRef,
      spaceMenuRef: noopRef,
      capBtnRef: noopRef,
      spaceBtnRef: noopRef,
      fileInputRef: noopRef,
      dragCounter,
      dragging: false,
      capMenuOpen: false,
      spaceMenuOpen: false,
      attachments: [],
      attachmentError: null,
      activeCap,
      knowledgeBases: [],
      llmOptions: [],
      activeLLMDefault: null,
      llmSelection: null,
      llmOptionsLoading: false,
      llmOptionsError: false,

      selectedHistorySessions: [],
      selectedAgentSessions: [],
      selectedQuestionEntries: [],
      selectedPersona: null,
      selectedKnowledgeBases: [],
      isStreaming: false,
      capabilityNeedsConfig: false,
      capabilityConfigConfirmed: false,
      onRequestConfigConfirm: noop,
      capabilities: [activeCap],
      onSetCapMenuOpen: noop,
      onSetSpaceMenuOpen: noop,
      onToggleKB: noop,
      onSelectLLM: noop,

      onSelectHistoryPicker: noop,
      onSelectAgentsPicker: noop,
      onSelectQuestionBankPicker: noop,
      onSelectPersonaPicker: noop,
      onClearPersona: noop,
      onSend: noop,
      onRemoveAttachment: noop,
      onRemoveHistory: noop,
      onRemoveAgent: noop,

      onRemoveQuestion: noop,
      onDragEnter: noop,
      onDragLeave: noop,
      onDragOver: noop,
      onDrop: noop,
      onPaste: noop,
      onAddFiles: noop, onRestoreAttachments: noop,
      onSelectCapability: noop,
      onCancelStreaming: noop,
    };

    const view = render(
      <ChatComposer {...baseProps} hasMessages={false} pinned={false} />,
    );
    const heroEl = composerRef.current;
    const heroClass = heroEl?.className ?? "";
    expect(heroClass).toContain("max-w-[768px]");
    expect(heroEl?.style.transition).toBe("max-width 650ms cubic-bezier(0.16, 1, 0.3, 1)");

    view.rerender(
      <ChatComposer {...baseProps} hasMessages={false} pinned={true} />,
    );
    const loadingEl = composerRef.current;
    const loadingClass = loadingEl?.className ?? "";
    expect(loadingClass).toContain("max-w-[960px]");
    expect(loadingClass).toContain("w-full");
    expect(loadingClass).toContain("mx-auto");
    expect(loadingClass).toContain("px-6");
    expect(loadingClass).toContain("pb-5");
    expect(loadingClass).toContain("pt-1");
    expect(loadingEl?.style.width).toBe("");
    expect(loadingEl?.style.maxWidth).toBe("");
    expect(loadingEl?.style.transition).toBe("");

    view.rerender(
      <ChatComposer {...baseProps} hasMessages={true} pinned={false} />,
    );
    const loadedEl = composerRef.current;
    expect(loadedEl?.className).toBe(loadingClass);
    expect(loadedEl?.style.width).toBe(loadingEl?.style.width);
    expect(loadedEl?.style.maxWidth).toBe(loadingEl?.style.maxWidth);
    expect(loadedEl?.style.transition).toBe("max-width 650ms cubic-bezier(0.16, 1, 0.3, 1)");

    view.unmount();
  });

  it("switches to bottom layout and runs a 250ms transform-only FLIP animation before route params update when navigating to an existing session", async () => {
    vi.resetModules();

    const matchMediaSpy = vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    const adapter = makeAdapter();
    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => null,
    });

    const animateSpy = vi.fn(() => ({
      cancel: vi.fn(),
      onfinish: null,
    }));

    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        composerRef: React.RefObject<HTMLDivElement | null>;
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        const pinnedRef = props.pinned;
        return (
          <div
            ref={(node) => {
              props.composerRef.current = node;
              if (node) {
                node.animate = animateSpy as unknown as typeof node.animate;
                node.getBoundingClientRect = () =>
                  ({
                    top: pinnedRef ? 700 : 320,
                    left: 0,
                    right: 800,
                    bottom: (pinnedRef ? 700 : 320) + 120,
                    width: 800,
                    height: 120,
                    x: 0,
                    y: pinnedRef ? 700 : 320,
                    toJSON: () => ({}),
                  }) as DOMRect;
              }
            }}
            data-testid="mock-composer"
            data-has-messages={String(props.hasMessages)}
            data-docked={String(Boolean(props.docked))}
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );
    const { navigateTask } = await import("@/lib/workspace-scope");
    const {
      COMPOSER_OPEN_SLIDE_DURATION_MS,
      COMPOSER_SLIDE_EASING,
      clearOpeningChatSession,
    } = await import("@/lib/chat-opening");

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");
    expect(composer.getAttribute("data-pinned")).toBe("false");
    expect((composer.nextElementSibling as HTMLElement | null)?.style.flexGrow).toBe("1.4");

    const push = vi.fn();
    await act(async () => {
      navigateTask("/chat/existing-session-2", push);
    });

    // Route param is still null, yet layout has already switched to bottom
    // and the transform-only FLIP animation has launched.
    expect(push).toHaveBeenCalledTimes(1);
    expect(composer.getAttribute("data-pinned")).toBe("true");
    const spacer = composer.nextElementSibling as HTMLElement | null;
    expect(spacer?.style.flexGrow).toBe("0");
    expect(spacer?.style.transition ?? "").not.toContain("flex-grow");
    expect(animateSpy).toHaveBeenCalledTimes(1);
    const [keyframes, timing] = animateSpy.mock.calls[0] as unknown as [
      Array<Record<string, string>>,
      KeyframeAnimationOptions,
    ];
    expect(keyframes).toHaveLength(2);
    expect(Object.keys(keyframes[0])).toEqual(["transform"]);
    expect(Object.keys(keyframes[1])).toEqual(["transform"]);
    expect(keyframes[0].transform).toMatch(/^translateY\(-\d+(\.\d+)?px\)$/);
    expect(keyframes[1].transform).toBe("translateY(0px)");
    expect(timing).toEqual({
      duration: COMPOSER_OPEN_SLIDE_DURATION_MS,
      easing: COMPOSER_SLIDE_EASING,
    });

    view.unmount();
    clearOpeningChatSession();
    matchMediaSpy.mockRestore();
  });

  it("skips the FLIP animation when prefers-reduced-motion: reduce is active", async () => {
    vi.resetModules();

    const matchMediaSpy = vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));

    const adapter = makeAdapter();
    mockWorkspaceShell({
      getAdapter: () => adapter,
      getRouteSessionId: () => null,
    });

    const animateSpy = vi.fn(() => ({
      cancel: vi.fn(),
      onfinish: null,
    }));

    mockModule("@/components/chat/home/ChatComposer", async () => ({
      default: function MockChatComposer(props: {
        composerRef: React.RefObject<HTMLDivElement | null>;
        hasMessages: boolean;
        docked?: boolean;
        pinned?: boolean;
      }) {
        const pinnedRef = props.pinned;
        return (
          <div
            ref={(node) => {
              props.composerRef.current = node;
              if (node) {
                node.animate = animateSpy as unknown as typeof node.animate;
                node.getBoundingClientRect = () =>
                  ({
                    top: pinnedRef ? 700 : 320,
                    left: 0,
                    right: 800,
                    bottom: (pinnedRef ? 700 : 320) + 120,
                    width: 800,
                    height: 120,
                    x: 0,
                    y: pinnedRef ? 700 : 320,
                    toJSON: () => ({}),
                  }) as DOMRect;
              }
            }}
            data-testid="mock-composer"
            data-pinned={String(Boolean(props.pinned))}
          />
        );
      },
    }));

    const { default: ChatWorkspace } = await import(
      "@/features/chat/components/ChatWorkspace"
    );
    const { navigateTask } = await import("@/lib/workspace-scope");
    const { clearOpeningChatSession } = await import("@/lib/chat-opening");

    const view = render(<ChatWorkspace />);
    const composer = view.getByTestId("mock-composer");

    const push = vi.fn();
    await act(async () => {
      navigateTask("/chat/existing-session-3", push);
    });

    expect(composer.getAttribute("data-pinned")).toBe("true");
    expect((composer.nextElementSibling as HTMLElement | null)?.style.flexGrow).toBe("0");
    expect(animateSpy).not.toHaveBeenCalled();

    view.unmount();
    clearOpeningChatSession();
    matchMediaSpy.mockRestore();
  });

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
