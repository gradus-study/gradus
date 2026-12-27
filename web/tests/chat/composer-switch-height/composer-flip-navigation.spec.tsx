// MIT-licensed project file (not derived from DeepTutor sources).
// Composer layout animation during chat navigation.
import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import { cleanupComposerWorkspace, makeAdapter, mockModule, mockWorkspaceShell, resetComposerWorkspace } from "@/tests/helpers/composer-workspace";

initI18n("en");

describe("composer height and switch stability", () => {
  beforeEach(resetComposerWorkspace);
  afterEach(cleanupComposerWorkspace);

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
});
