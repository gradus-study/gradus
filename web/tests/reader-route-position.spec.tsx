// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import { TmReader } from "@/features/ui-layout/tm/reader/TmReader";
import { initI18n } from "@/i18n/init";
import {
  LocalReaderPositionStore,
  type ReaderDataSource,
  type ReaderPage,
  type ReaderPageRef,
} from "@/lib/reader";
import { settleReaderPages } from "./helpers/reader";

const route = vi.hoisted(() => ({
  bookId: "synth-lighthouse-notes",
  search: "source=synth",
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useParams: () => ({ bookId: route.bookId }),
  useSearchParams: () => new URLSearchParams(route.search),
  useRouter: () => ({ replace: route.replace, back: vi.fn(), push: vi.fn() }),
}));

vi.mock("@/hooks/useAuthStatus", () => ({
  useAuthStatus: () => ({
    enabled: true,
    authenticated: true,
    isAdmin: false,
    userId: "learner-1",
    statusAvailable: true,
    loading: false,
  }),
}));

vi.mock("@/lib/reader", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/reader")>();
  return {
    ...actual,
    createReaderDataSource: () => new actual.SynthReaderDataSource(),
  };
});

initI18n("en");

const BOOK = "synth-lighthouse-notes";

const LATE_PAGES: ReaderPageRef[] = Array.from({ length: 5 }, (_, index) => ({
  id: `synth-p-${index + 1}`,
  title: `Page ${index + 1}`,
  chapterId: "synth-ch-1",
  chapterTitle: "Chapter one",
  index,
}));

/** A book whose first table of contents predates its last page. */
class LatePageSource implements ReaderDataSource {
  constructor(private readonly complete: boolean) {}

  async getBook() {
    return { id: BOOK, title: "Late page book" };
  }

  async getToc() {
    return {
      bookId: BOOK,
      pages: this.complete ? LATE_PAGES : LATE_PAGES.slice(0, 4),
    };
  }

  async getPage(_bookId: string, pageId: string): Promise<ReaderPage> {
    const page = LATE_PAGES.find((candidate) => candidate.id === pageId);
    if (!page) throw new Error(`Page ${pageId} not found`);
    return { ...page, bookId: BOOK, quality: "ok", blocks: [], imageUrl: null };
  }
}

describe("the full-screen reader route", () => {
  beforeEach(() => {
    window.localStorage.clear();
    window.history.replaceState(null, "", "/learning/reader/synth-lighthouse-notes?source=synth");
    route.bookId = BOOK;
    route.search = "source=synth";
    route.replace.mockClear();
  });

  afterEach(() => {
    cleanup();
  });

  it("resumes at the page the learner last read", async () => {
    new LocalReaderPositionStore().save("learner-1", BOOK, "synth-p-4");

    render(<TmReader />);

    expect(await screen.findByTitle("Page 4 of 5")).toBeInTheDocument();
  });

  it("never records a page of the previous book as progress in the next one", async () => {
    const pagesOf = (bookId: string) =>
      LATE_PAGES.map((page) => ({ ...page, id: `${bookId}-p-${page.index + 1}` }));
    const source: ReaderDataSource = {
      getBook: async (id) => ({ id, title: id }),
      getToc: async (bookId) => ({ bookId, pages: pagesOf(bookId) }),
      getPage: async (bookId, pageId) => ({
        ...pagesOf(bookId).find((page) => page.id === pageId)!,
        bookId,
        quality: "ok",
        blocks: [],
        imageUrl: null,
      }),
    };
    const save = vi.fn();
    const positionStore = { load: () => null, save };
    const reader = (bookId: string) => (
      <ReaderScreen
        bookId={bookId}
        dataSource={source}
        positionStore={positionStore}
        userId="learner-1"
      />
    );
    const view = render(reader("first"));
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith("learner-1", "first", "first-p-1"),
    );

    view.rerender(reader("second"));
    await waitFor(() =>
      expect(save).toHaveBeenLastCalledWith("learner-1", "second", "second-p-1"),
    );
    for (const [, bookId, pageId] of save.mock.calls) {
      expect(pageId).toBe(`${bookId}-p-1`);
    }
  });

  it("starts at the first page without a reading record", async () => {
    render(<TmReader />);

    expect(await screen.findByTitle("Page 1 of 5")).toBeInTheDocument();
  });

  it("lets an explicit page in the link win over the reading record", async () => {
    new LocalReaderPositionStore().save("learner-1", BOOK, "synth-p-4");
    route.search = "source=synth&page=synth-p-2";

    render(<TmReader />);

    expect(await screen.findByTitle("Page 2 of 5")).toBeInTheDocument();
  });

  it("mirrors a page change into history without a router navigation", async () => {
    render(<TmReader />);

    await screen.findByTitle("Page 1 of 5");
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(await screen.findByTitle("Page 2 of 5")).toBeInTheDocument();

    await waitFor(() =>
      expect(window.location.search).toContain("page=synth-p-2"),
    );
    expect(route.replace).not.toHaveBeenCalled();
  });

  it("applies a route page when a later table of contents includes it", async () => {
    const partial = new LatePageSource(false);
    const view = render(
      <ReaderScreen
        bookId={BOOK}
        dataSource={partial}
        initialPageId="synth-p-1"
        userId="learner-1"
      />,
    );
    expect(await screen.findByTitle("Page 1 of 4")).toBeInTheDocument();

    // The route now names the page the first TOC stops short of. It cannot be
    // mirrored yet, so the reader stays where it is.
    view.rerender(
      <ReaderScreen
        bookId={BOOK}
        dataSource={partial}
        initialPageId="synth-p-5"
        userId="learner-1"
      />,
    );
    await waitFor(() =>
      expect(screen.getByTitle("Page 1 of 4")).toBeInTheDocument(),
    );

    // New contents arrive with the page. The route page must still apply
    // instead of staying "already mirrored" against the incomplete TOC.
    view.rerender(
      <ReaderScreen
        bookId={BOOK}
        dataSource={new LatePageSource(true)}
        initialPageId="synth-p-5"
        userId="learner-1"
      />,
    );
    expect(await screen.findByTitle("Page 5 of 5")).toBeInTheDocument();
    await settleReaderPages();
  });
});
