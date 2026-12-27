// MIT-licensed project file (not derived from DeepTutor sources).
// Side panel reader opening, sizing and URL restoration.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import SessionViewerPanel, {
  type SessionViewerPanelHandle,
} from "@/components/chat/home/SessionViewerPanel";
import { buildSessionActivity } from "@/lib/session-activity";
import { readerTest as it, settleReaderPages } from "@/tests/helpers/reader";
import { readerPanel, synthTarget, SYNTH_BOOK } from "@/tests/helpers/reader-sidebar";

const api = vi.hoisted(() => ({
  listSessionThreads: vi.fn(async () => [] as unknown[]),
  getSession: vi.fn(async () => ({ messages: [] as unknown[] })),
}));

vi.mock("@/components/tasks/TaskPanelSection", () => ({ default: () => null }));
vi.mock("@/components/quiz/FollowupChatComposer", () => ({ default: () => null }));
vi.mock("@/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({
    enabled: false,
    authenticated: false,
    isAdmin: false,
    userId: "learner-1",
    statusAvailable: true,
    loading: false,
  }),
}));
vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listSessionThreads: api.listSessionThreads,
  getSession: api.getSession,
}));

beforeEach(() => {
  window.history.replaceState(null, "", "/chat?dt_workspace=");
});

// Tests that render the reader leave its remaining pages in flight; settle
// them while the tree is still mounted so they land inside act.
afterEach(async () => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  await settleReaderPages();
  cleanup();
  api.listSessionThreads.mockReset().mockResolvedValue([]);
  api.getSession.mockReset().mockResolvedValue({ messages: [] });
});

describe("side panel reader", () => {
  it("opens a web source in a web tab with its browser fallback", async () => {
    const { ref } = readerPanel();
    await screen.findByRole("button", { name: "New tab" });

    act(() => ref.current?.openWebTab("https://example.com/notes"));

    const frame = await waitFor(() => {
      const node = document.querySelector("iframe");
      expect(node).not.toBeNull();
      return node as HTMLIFrameElement;
    });
    expect(frame).toHaveAttribute("src", "https://example.com/notes");
    expect(await screen.findByRole("button", { name: "Open in browser" })).toBeVisible();
  });

  it("opens the cited book in a 440px reader column and writes the URL", async () => {
    const { ref } = readerPanel();
    await screen.findByRole("button", { name: "New tab" });

    act(() => ref.current?.openReaderTab(synthTarget()));

    expect(await screen.findByRole("button", { name: "Reading" })).toBeVisible();
    expect(await screen.findByRole("heading", { name: "夜航记录" })).toBeInTheDocument();
    expect(screen.getByText("Cited page")).toBeInTheDocument();
    expect(
      document.querySelector("[data-reader-cited='true']"),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(
        document.documentElement.style.getPropertyValue("--viewer-width"),
      ).toBe("440px");
    });
    await waitFor(() => {
      expect(new URLSearchParams(window.location.search).get("readerBook")).toBe(
        SYNTH_BOOK,
      );
    });
    expect(new URLSearchParams(window.location.search).get("readerPage")).toBe(
      "synth-p-3",
    );
    expect(new URLSearchParams(window.location.search).get("readerCited")).toBe(
      "synth-p-3",
    );
    expect(new URLSearchParams(window.location.search).get("readerSource")).toBe(
      "synth",
    );

    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByTitle("Page 4 of 5")).toBeInTheDocument();
    await waitFor(() => {
      expect(new URLSearchParams(window.location.search).get("readerPage")).toBe(
        "synth-p-4",
      );
    });

    const back = await screen.findByRole("button", { name: "Back to cited page" });
    fireEvent.click(back);
    expect(await screen.findByTitle("Page 3 of 5")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Close tab" }));
    await waitFor(() => {
      expect(new URLSearchParams(window.location.search).has("readerBook")).toBe(false);
    });
  });

  it("gives the reader a third of a wide viewport and restores other panels", async () => {
    const originalInnerWidth = window.innerWidth;
    Object.defineProperty(window, "innerWidth", {
      configurable: true,
      value: 1800,
    });
    try {
      const { ref } = readerPanel();
      await screen.findByRole("button", { name: "New tab" });
      act(() => ref.current?.openReaderTab(synthTarget()));

      await waitFor(() => {
        expect(
          document.documentElement.style.getPropertyValue("--viewer-width"),
        ).toBe("600px");
      });

      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        value: 2100,
      });
      act(() => {
        window.dispatchEvent(new Event("resize"));
      });
      await waitFor(() => {
        expect(
          document.documentElement.style.getPropertyValue("--viewer-width"),
        ).toBe("700px");
      });

      fireEvent.click(screen.getByRole("button", { name: "Close tab" }));
      await waitFor(() => {
        expect(
          document.documentElement.style.getPropertyValue("--viewer-width"),
        ).toBe("520px");
      });
    } finally {
      Object.defineProperty(window, "innerWidth", {
        configurable: true,
        value: originalInnerWidth,
      });
    }
  });

  it("restores the open reader from the URL after a refresh", async () => {
    window.history.replaceState(
      null,
      "",
      `/chat?dt_workspace=&readerBook=${SYNTH_BOOK}&readerPage=synth-p-4&readerCited=synth-p-3&readerSource=synth`,
    );
    readerPanel();

    expect(await screen.findByRole("heading", { name: "铜锈与旧刻度" })).toBeInTheDocument();
    expect(screen.getByTitle("Page 4 of 5")).toBeInTheDocument();
    expect(screen.getByText("Cited page")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Back to cited page" })).toBeInTheDocument();
  });

  it("leaves the restore URL intact while the closed panel waits for the shell", async () => {
    const restoreUrl =
      `/chat?dt_workspace=&readerBook=${SYNTH_BOOK}&readerPage=synth-p-4` +
      "&readerCited=synth-p-3&readerSource=synth";
    window.history.replaceState(null, "", restoreUrl);
    const ref = createRef<SessionViewerPanelHandle>();
    render(
      <SessionViewerPanel
        ref={ref}
        open={false}
        sessionId="session-a"
        sessionKey="session-a"
        activity={buildSessionActivity([])}
        onClose={() => {}}
        onAutoOpen={() => {}}
      />,
    );

    await waitFor(() => {
      expect(window.location.search).toContain(`readerBook=${SYNTH_BOOK}`);
    });
    expect(window.location.pathname + window.location.search).toBe(restoreUrl);
  });
});
