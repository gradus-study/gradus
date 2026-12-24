// MIT-licensed project file (not derived from DeepTutor sources).

import { act, render, screen, waitFor } from "@testing-library/react";
import { useEffect } from "react";
import { describe, expect, it } from "vitest";

import { useReaderPages } from "@/features/ui-layout/tm/reader/useReaderPages";
import type {
  ReaderBook,
  ReaderDataSource,
  ReaderPage,
  ReaderToc,
} from "@/lib/reader";

/**
 * A source whose pages never settle on their own, so a test can decide when —
 * and whether — a request resolves.
 */
class DeferredReaderSource implements ReaderDataSource {
  readonly pending: Array<{
    bookId: string;
    pageId: string;
    resolve: (page: ReaderPage) => void;
    reject: (error: unknown) => void;
  }> = [];

  getBook(): Promise<ReaderBook> {
    return Promise.reject(new Error("useReaderPages does not call getBook"));
  }

  getToc(): Promise<ReaderToc> {
    return Promise.reject(new Error("useReaderPages does not call getToc"));
  }

  getPage(bookId: string, pageId: string): Promise<ReaderPage> {
    return new Promise((resolve, reject) => {
      this.pending.push({ bookId, pageId, resolve, reject });
    });
  }
}

function deferredPage(bookId: string, pageId: string): ReaderPage {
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
  useEffect(() => {
    loadPage(pageId);
  }, [loadPage, pageId]);

  const entry = entries.get(pageId);
  const label =
    entry?.status === "ready"
      ? `ready:${entry.page.bookId}:${entry.page.id}`
      : (entry?.status ?? "absent");
  return <output data-testid="page-status">{label}</output>;
}

describe("useReaderPages cancellation", () => {
  it("ignores a page that resolves after the reader unmounts", async () => {
    const source = new DeferredReaderSource();
    const { unmount } = render(
      <Harness source={source} bookId="book-a" pageId="page-1" />,
    );

    expect(await screen.findByTestId("page-status")).toHaveTextContent(
      "loading",
    );
    expect(source.pending).toHaveLength(1);

    unmount();

    // The setup file turns any act warning into a thrown error, so resolving
    // outside a live tree must stay silent here.
    await act(async () => {
      source.pending[0].resolve(deferredPage("book-a", "page-1"));
    });
    await act(async () => {});

    expect(screen.queryByTestId("page-status")).toBeNull();
  });

  it("ignores a page that rejects after the reader unmounts", async () => {
    const source = new DeferredReaderSource();
    const { unmount } = render(
      <Harness source={source} bookId="book-a" pageId="page-1" />,
    );

    expect(await screen.findByTestId("page-status")).toHaveTextContent(
      "loading",
    );

    unmount();

    await act(async () => {
      source.pending[0].reject(new Error("offline"));
    });
    await act(async () => {});

    expect(screen.queryByTestId("page-status")).toBeNull();
  });

  it("drops the previous book's page when it resolves after the book changes", async () => {
    const source = new DeferredReaderSource();
    const { rerender } = render(
      <Harness source={source} bookId="book-a" pageId="page-1" />,
    );

    expect(await screen.findByTestId("page-status")).toHaveTextContent(
      "loading",
    );

    rerender(<Harness source={source} bookId="book-b" pageId="page-1" />);
    await waitFor(() => expect(source.pending).toHaveLength(2));
    expect(source.pending[1]).toMatchObject({
      bookId: "book-b",
      pageId: "page-1",
    });

    // The old column's page settles last. It must not fill the new book's slot
    // with the previous book's content.
    await act(async () => {
      source.pending[0].resolve(deferredPage("book-a", "page-1"));
    });
    expect(screen.getByTestId("page-status")).toHaveTextContent("loading");

    await act(async () => {
      source.pending[1].resolve(deferredPage("book-b", "page-1"));
    });
    expect(screen.getByTestId("page-status")).toHaveTextContent(
      "ready:book-b:page-1",
    );
  });

});
