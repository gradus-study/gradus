// MIT-licensed project file (not derived from DeepTutor sources).
// Composer pinning and width while a chat loads.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { cleanupComposerWorkspace, makeAdapter, mockModule, mockWorkspaceShell, resetComposerWorkspace } from "@/tests/helpers/composer-workspace";

initI18n("en");

describe("composer height and switch stability", () => {
  beforeEach(resetComposerWorkspace);
  afterEach(cleanupComposerWorkspace);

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
});
