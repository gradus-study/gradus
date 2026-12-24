// MIT-licensed project file (not derived from DeepTutor sources).

import { act, render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode, useEffect } from "react";
import { describe, expect, it } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { useReaderPages } from "@/features/ui-layout/tm/reader/useReaderPages";
import { initI18n } from "@/i18n/init";
import {
  SynthReaderDataSource,
  type ReaderBook,
  type ReaderDataSource,
  type ReaderPage,
  type ReaderToc,
} from "@/lib/reader";

import { settleReaderPages } from "./helpers/reader";

initI18n("en");

function page(bookId: string, pageId: string): ReaderPage {
  return {
    id: pageId,
    title: pageId,
    chapterId: "chapter-1",
    chapterTitle: "Chapter 1",
    index: 0,
    bookId,
    quality: "ok",
    blocks: [],
    imageUrl: null,
  };
}

/** Answers every page immediately and records what it was asked for. */
class ImmediateReaderSource implements ReaderDataSource {
  readonly requested: Array<{ bookId: string; pageId: string }> = [];

  getBook(): Promise<ReaderBook> {
    return Promise.reject(new Error("useReaderPages does not call getBook"));
  }

  getToc(): Promise<ReaderToc> {
    return Promise.reject(new Error("useReaderPages does not call getToc"));
  }

  getPage(bookId: string, pageId: string): Promise<ReaderPage> {
    this.requested.push({ bookId, pageId });
    return Promise.resolve(page(bookId, pageId));
  }
}

/** A page whose request only settles when the test says so. */
class DeferredReaderSource implements ReaderDataSource {
  readonly pending: Array<(page: ReaderPage) => void> = [];

  getBook(): Promise<ReaderBook> {
    return Promise.reject(new Error("useReaderPages does not call getBook"));
  }

  getToc(): Promise<ReaderToc> {
    return Promise.reject(new Error("useReaderPages does not call getToc"));
  }

  getPage(bookId: string, pageId: string): Promise<ReaderPage> {
    return new Promise((resolve) => {
      this.pending.push(() => resolve(page(bookId, pageId)));
    });
  }
}

/**
 * Requests its page from an effect, the way `useLazyPage` asks for a page that
 * mounts without an IntersectionObserver. Child effects run before the hook's
 * own effect, which is the order StrictMode's second mount exposes.
 */
function PageRequest({
  pageId,
  onLoad,
}: {
  pageId: string;
  onLoad: (pageId: string) => void;
}) {
  useEffect(() => {
    onLoad(pageId);
  }, [onLoad, pageId]);
  return null;
}

function Harness({
  source,
  bookId,
  pageId,
}: {
  source: ReaderDataSource;
  bookId: string;
  pageId: string;
}) {
  const { entries, loadPage } = useReaderPages(source, bookId);

  const entry = entries.get(pageId);
  const label =
    entry?.status === "ready"
      ? `ready:${entry.page.bookId}:${entry.page.id}`
      : (entry?.status ?? "absent");
  return (
    <>
      <PageRequest pageId={pageId} onLoad={loadPage} />
      <output data-testid="page-status">{label}</output>
    </>
  );
}

describe("useReaderPages under StrictMode", () => {
  it("still loads a page after the simulated unmount", async () => {
    const source = new ImmediateReaderSource();
    render(
      <StrictMode>
        <Harness source={source} bookId="book-a" pageId="page-1" />
      </StrictMode>,
    );

    await waitFor(() =>
      expect(screen.getByTestId("page-status")).toHaveTextContent(
        "ready:book-a:page-1",
      ),
    );
    // The remount reuses the request instead of fetching the page twice.
    expect(source.requested).toEqual([{ bookId: "book-a", pageId: "page-1" }]);
  });

  it("drops a page that resolves after the reader really unmounts", async () => {
    const source = new DeferredReaderSource();
    const { unmount } = render(
      <StrictMode>
        <Harness source={source} bookId="book-a" pageId="page-1" />
      </StrictMode>,
    );

    expect(await screen.findByTestId("page-status")).toHaveTextContent(
      "loading",
    );
    expect(source.pending).toHaveLength(1);

    unmount();

    // The setup file turns any act warning into a thrown error, so a late
    // resolution must stay silent as well as invisible.
    await act(async () => {
      source.pending[0](page("book-a", "page-1"));
    });
    await act(async () => {});

    expect(screen.queryByTestId("page-status")).toBeNull();
  });

  it("shows a loaded page when the reader renders under StrictMode", async () => {
    render(
      <StrictMode>
        <ReaderScreen
          bookId="synth-lighthouse-notes"
          dataSource={new SynthReaderDataSource()}
          initialPageId="synth-p-1"
          userId="learner-strict"
        />
      </StrictMode>,
    );

    await waitFor(() => {
      const slot = document.querySelector<HTMLElement>(
        '[data-reader-page-id="synth-p-1"]',
      );
      expect(slot).not.toBeNull();
      expect(within(slot!).getByText(/清晨五点/)).toBeInTheDocument();
    });

    await settleReaderPages();
  });
});
