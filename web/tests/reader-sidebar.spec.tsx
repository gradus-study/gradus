// MIT-licensed project file (not derived from DeepTutor sources).
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { createRef, useEffect } from "react";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import AssistantResponse from "@/components/common/AssistantResponse";
import SessionViewerPanel, {
  type SessionViewerPanelHandle,
  type SessionViewerPanelProps,
} from "@/components/chat/home/SessionViewerPanel";
import {
  ReaderTabProvider,
  useReaderTabOpener,
  type ReaderTabController,
} from "@/context/ReaderTabContext";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { initI18n } from "@/i18n/init";
import { buildSessionActivity } from "@/lib/session-activity";
import {
  CitationResolver,
  clearSidebarReaderState,
  decodeReaderBookId,
  encodeReaderBookId,
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  readSidebarReaderState,
  SynthReaderDataSource,
  writeSidebarReaderState,
  type ReaderDataSource,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "./helpers/reader";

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

const api = vi.hoisted(() => ({
  listSessionThreads: vi.fn(async () => [] as unknown[]),
  getSession: vi.fn(async () => ({ messages: [] as unknown[] })),
}));
vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listSessionThreads: api.listSessionThreads,
  getSession: api.getSession,
}));

initI18n("en");

const SYNTH_BOOK = "synth-lighthouse-notes";
const REFLOW_LABEL = "Current: reflowed. Click to switch to the original.";
const ORIGINAL_LABEL = "Current: original. Click to switch to reflowed.";
const SCROLL_LABEL = "Current: scrolling. Click to switch to one page at a time.";
const PAGED_LABEL = "Current: one page at a time. Click to switch to scrolling.";

function synthTarget(citedPageId = "synth-p-3") {
  return {
    bookId: SYNTH_BOOK,
    pageId: citedPageId,
    citedPageId,
    source: "synth",
    label: "北岬灯塔养护札记",
  };
}

function readerPanel() {
  const ref = createRef<SessionViewerPanelHandle>();
  const props: SessionViewerPanelProps = {
    open: true,
    sessionId: "session-a",
    sessionKey: "session-a",
    activity: buildSessionActivity([]),
    onClose: () => {},
    onAutoOpen: () => {},
  };
  const view = render(<SessionViewerPanel ref={ref} {...props} />);
  return { ref, view, props };
}

function ReaderHandlerProbe({
  onReady,
}: {
  onReady: (controller: ReaderTabController) => void;
}) {
  const controller = useReaderTabOpener();
  useEffect(() => {
    if (controller) onReady(controller);
  }, [controller, onReady]);
  return null;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/chat?dt_workspace=");
});

afterEach(async () => {
  // Tests that render the reader leave its remaining pages in flight; settle
  // them while the tree is still mounted so they land inside act.
  vi.useRealTimers();
  vi.restoreAllMocks();
  await settleReaderPages();
  cleanup();
  api.listSessionThreads.mockReset().mockResolvedValue([]);
  api.getSession.mockReset().mockResolvedValue({ messages: [] });
});

describe("sidebar reader URL state", () => {
  it("round-trips the book, page, cited page and source without dropping other query keys", () => {
    writeSidebarReaderState({
      bookId: "kb1.book.page",
      pageId: "12",
      citedPageId: "9",
      source: "synth",
    });

    expect(window.location.search).toContain("readerBook=kb1.book.page");
    expect(window.location.search).toContain("readerPage=12");
    expect(window.location.search).toContain("readerCited=9");
    expect(window.location.search).toContain("readerSource=synth");
    expect(new URLSearchParams(window.location.search).get("dt_workspace")).toBe("");
    expect(readSidebarReaderState()).toEqual({
      bookId: "kb1.book.page",
      pageId: "12",
      citedPageId: "9",
      source: "synth",
    });

    clearSidebarReaderState();
    expect(readSidebarReaderState()).toBeNull();
    expect(window.location.search).toBe("?dt_workspace=");
  });
});

describe("citation targets", () => {
  it("maps the backend's RAG source row to a stable book and page", () => {
    const targets = CitationResolver.fromEvents([
      {
        type: "sources",
        stage: "responding",
        metadata: {
          sources: [
            { type: "web", url: "https://example.com", title: "Web result" },
            {
              type: "rag",
              kb_name: "math kb",
              document_key: "unit/source.pdf",
              page: 12,
              file_name: "source.pdf",
            },
            {
              type: "rag",
              kb_name: "physics kb",
              source: "book.pdf",
              page_index: 2,
            },
            {
              type: "rag",
              kb_name: "visual kb",
              file_name: "figures/plate.pdf",
              page: 7,
            },
          ],
        },
      },
    ] as never).bookTargets();

    expect(targets.has("1")).toBe(false);
    expect(targets.get("2")).toMatchObject({ pageId: "12", citedPageId: "12" });
    expect(targets.get("rag-2")?.bookId).toBe(
      encodeReaderBookId("math kb", "unit/source.pdf"),
    );
    expect(targets.get("src-3")).toMatchObject({ pageId: "3", citedPageId: "3" });
    expect(decodeReaderBookId(targets.get("3")!.bookId)).toEqual({
      kbName: "physics kb",
      documentKey: "book.pdf",
    });
    expect(decodeReaderBookId(targets.get("4")!.bookId)).toEqual({
      kbName: "visual kb",
      documentKey: "figures/plate.pdf",
    });
  });

  it("opens the side reader from a knowledge-base citation marker", async () => {
    const open = vi.fn();
    render(
      <ReaderTabProvider>
        <ReaderHandlerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse
          content={'A grounded claim [2](#references "citation").'}
          events={[
            {
              type: "sources",
              stage: "responding",
              metadata: {
                sources: [
                  { type: "web", url: "https://example.com", title: "Web" },
                  {
                    type: "rag",
                    kb_name: "math kb",
                    document_key: "unit/source.pdf",
                    page: 12,
                    file_name: "source.pdf",
                  },
                ],
              },
            },
          ] as never}
        />
      </ReaderTabProvider>,
    );

    fireEvent.click(await screen.findByRole("link", { name: "2" }));
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({
        bookId: encodeReaderBookId("math kb", "unit/source.pdf"),
        pageId: "12",
        citedPageId: "12",
      }),
    );
  });

  it("opens the reader from a citation in a Chinese-named knowledge base", async () => {
    const open = vi.fn();
    render(
      <ReaderTabProvider>
        <ReaderHandlerProbe
          onReady={(controller) => controller.setOpenHandler(open)}
        />
        <AssistantResponse
          content={'A grounded claim [1](#references "citation").'}
          events={[
            {
              type: "sources",
              stage: "responding",
              metadata: {
                sources: [
                  {
                    type: "rag",
                    kb_name: "我的资料",
                    document_key: "题库/错题.pdf",
                    page: 3,
                    file_name: "错题.pdf",
                  },
                ],
              },
            },
          ] as never}
        />
      </ReaderTabProvider>,
    );

    const bookId = encodeReaderBookId("我的资料", "题库/错题.pdf");
    expect(decodeReaderBookId(bookId)).toEqual({
      kbName: "我的资料",
      documentKey: "题库/错题.pdf",
    });

    fireEvent.click(await screen.findByRole("link", { name: "1" }));
    expect(open).toHaveBeenCalledWith(
      expect.objectContaining({
        bookId,
        pageId: "3",
        citedPageId: "3",
      }),
    );
  });
});

describe("reader citation affordances", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it("marks the cited page and returns to it from another page", async () => {
    const onOpenInLibrary = vi.fn();
    const onViewInLibrary = vi.fn();
    render(
      <ReaderScreen
        bookId={SYNTH_BOOK}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-3"
        citedPageId="synth-p-3"
        onOpenInLibrary={onOpenInLibrary}
        onViewInLibrary={onViewInLibrary}
      />,
    );

    const heading = await screen.findByRole("heading", { name: "夜航记录" });
    const citedArticle = heading.closest("article");
    expect(citedArticle).toHaveAttribute("data-reader-cited", "true");
    expect(screen.getAllByText("Cited page").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Back to cited page" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    fireEvent.click(screen.getByRole("button", { name: "Previous page" }));
    expect(await screen.findByTitle("Page 1 of 5")).toBeInTheDocument();
    const back = await screen.findByRole("button", { name: "Back to cited page" });
    fireEvent.click(back);

    expect(await screen.findByTitle("Page 3 of 5")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back to cited page" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Full screen" }));
    expect(onOpenInLibrary).toHaveBeenCalledWith("synth-p-3");

    fireEvent.click(
      screen.getByRole("button", { name: "View in knowledge base" }),
    );
    expect(onViewInLibrary).toHaveBeenCalledTimes(1);
  });

  it("keeps the page while switching view and undoes the change", async () => {
    render(
      <ReaderScreen
        bookId={SYNTH_BOOK}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-2"
        userId="learner-1"
      />,
    );
    await screen.findByRole("heading", { name: "风从海上来" });

    fireEvent.click(screen.getByRole("button", { name: REFLOW_LABEL }));
    expect(await screen.findByText("Reading view changed")).toBeInTheDocument();
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
    expect(
      new LocalReaderModeStore().load("learner-1", SYNTH_BOOK),
    ).toBe("original");

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.queryByText("Reading view changed")).toBeNull();
    expect(screen.getByRole("button", { name: REFLOW_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(new LocalReaderModeStore().load("learner-1", SYNTH_BOOK)).toBe("reflow");
    expect(screen.getByTitle("Page 2 of 5")).toBeInTheDocument();
  });

  it("keeps the page while switching layout, then undoes it", async () => {
    render(
      <ReaderScreen
        bookId={SYNTH_BOOK}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-3"
        userId="learner-1"
      />,
    );
    await screen.findByRole("heading", { name: "夜航记录" });

    fireEvent.click(screen.getByRole("button", { name: SCROLL_LABEL }));
    expect(await screen.findByText("Page layout changed")).toBeInTheDocument();
    expect(screen.getByTitle("Page 3 of 5")).toBeInTheDocument();
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(1);
    expect(
      new LocalReaderLayoutStore().load("learner-1", SYNTH_BOOK),
    ).toBe("paged");

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.queryByText("Page layout changed")).toBeNull();
    expect(screen.getByRole("button", { name: SCROLL_LABEL })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(5);
    expect(screen.getByTitle("Page 3 of 5")).toBeInTheDocument();
  });

  it("dismisses the undo toast after about four seconds", async () => {
    render(
      <ReaderScreen
        bookId={SYNTH_BOOK}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-1"
      />,
    );
    await screen.findByRole("heading", { name: "涨潮之前" });

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: REFLOW_LABEL }));
    expect(screen.getByText("Reading view changed")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(3999);
    });
    expect(screen.getByText("Reading view changed")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.queryByText("Reading view changed")).toBeNull();
  });

  it("gives the view toggles 44px touch targets on phones", async () => {
    render(
      <ReaderScreen
        bookId={SYNTH_BOOK}
        dataSource={new SynthReaderDataSource()}
        initialPageId="synth-p-1"
      />,
    );
    await screen.findByRole("heading", { name: "涨潮之前" });
    expect(screen.getByRole("button", { name: REFLOW_LABEL })).toHaveClass(
      "tm-reader-tool-button",
    );
    const css = readFileSync(
      `${process.cwd()}/features/ui-layout/tm/tm.css`,
      "utf8",
    );
    expect(css).toMatch(
      /@media \(max-width: 767\.98px\), \(pointer: coarse\)[\s\S]*?\.tm-reader-tool-button[\s\S]*?width:\s*44px[\s\S]*?height:\s*44px/,
    );
  });

  it("expands a page-only contents list to the cited page", async () => {
    const source: ReaderDataSource = {
      async getBook(bookId) {
        return { id: bookId, title: "Scanned book" };
      },
      async getToc(bookId) {
        return {
          bookId,
          pages: [
            {
              id: "1",
              title: "",
              chapterId: "",
              chapterTitle: "",
              index: 0,
            },
          ],
        };
      },
      async getPage(bookId, pageId) {
        return {
          id: pageId,
          bookId,
          title: "",
          chapterId: "",
          chapterTitle: "",
          index: Number(pageId) - 1,
          quality: "missing",
          blocks: [],
          imageUrl: null,
        };
      },
    };
    render(
      <ReaderScreen
        bookId="scanned"
        dataSource={source}
        initialPageId="12"
        citedPageId="12"
      />,
    );

    expect(await screen.findByTitle("Page 12 of 12")).toBeInTheDocument();
    expect(document.querySelectorAll("[data-reader-page-id]")).toHaveLength(12);
    await waitFor(() => {
      expect(
        document
          .querySelector('[data-reader-page-id="12"]')
          ?.querySelector('[data-reader-cited="true"]'),
      ).toBeInTheDocument();
    });
  });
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
