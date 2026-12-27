// MIT-licensed project file (not derived from DeepTutor sources).
// Address changes load the routed conversation through the persistent layout and route controller.
import { act, render } from "@testing-library/react";
import { useEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanupSessionSwitch, makeAdapter, mockCommonDeps, mockModule, setupSessionSwitch } from "./helpers/workspace-session-switch";


describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupSessionSwitch);
  afterEach(cleanupSessionSwitch);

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
});
