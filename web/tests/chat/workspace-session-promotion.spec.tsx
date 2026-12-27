// MIT-licensed project file (not derived from DeepTutor sources).
// Saving a draft preserves compose and announcement state until a real conversation switch.
import { ChatState } from "@/features/chat/ChatStateAdapter";
import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanupSessionSwitch, makeAdapter, mockCommonDeps, mockDynamicPanels, mockModule, setupSessionSwitch } from "./helpers/workspace-session-switch";

describe("ChatWorkspace persistent session switching", () => {
  beforeEach(setupSessionSwitch);
  afterEach(cleanupSessionSwitch);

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
});
