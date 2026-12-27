// MIT-licensed project file (not derived from DeepTutor sources).
// Composer height, editor readiness, and layout continuity.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { cleanupComposerWorkspace, makeAdapter, mockModule, mockWorkspaceShell, resetComposerWorkspace } from "@/tests/helpers/composer-workspace";

initI18n("en");

describe("composer height and switch stability", () => {
  beforeEach(resetComposerWorkspace);
  afterEach(cleanupComposerWorkspace);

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
});
