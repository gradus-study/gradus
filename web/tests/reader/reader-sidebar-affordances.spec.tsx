// MIT-licensed project file (not derived from DeepTutor sources).
// Reader citation marks, view controls and page layout affordances.
import { readFileSync } from "node:fs";

import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import {
  LocalReaderLayoutStore,
  LocalReaderModeStore,
  SynthReaderDataSource,
  type ReaderDataSource,
} from "@/lib/reader";
import { readerTest as it, settleReaderPages } from "@/tests/helpers/reader";
import {
  REFLOW_LABEL,
  SCROLL_LABEL,
  SYNTH_BOOK,
} from "@/tests/helpers/reader-sidebar";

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



// Tests that render the reader leave its remaining pages in flight; settle
// them while the tree is still mounted so they land inside act.
afterEach(async () => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  await settleReaderPages();
  cleanup();
});
