// MIT-licensed project file (not derived from DeepTutor sources).
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect } from "vitest";
import { ReaderScreen } from "@/features/ui-layout/tm/reader/ReaderScreen";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  ReaderBookCatalogHttpError,
} from "@/lib/reader";
import { readerTest as it } from "../helpers/reader";
import {
  BOOK_ID,
  CATALOG,
  RECORD,
  openDrawer,
  pageInput,
  pageLabel,
  setupReaderDrawerCleanup,
  sourceWith,
} from "../helpers/reader-catalog-fixtures";

describe("the reader drawer with a catalog", () => {
  setupReaderDrawerCleanup();

  it("shows the empty state without a retry when the catalog is refused", async () => {
    let calls = 0;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      async () => {
        calls += 1;
        throw new ReaderBookCatalogHttpError(422);
      },
    );
    const flush = async () => {
      for (let tick = 0; tick < 5; tick += 1) {
        await act(async () => {
          await Promise.resolve();
        });
      }
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="toc-permanent"
      />,
    );
    openDrawer();
    // The refusal is recorded by the source; the drawer then mirrors it.
    await waitFor(() =>
      expect(dataSource.tocCatalogPermanent(BOOK_ID)).toBe(true),
    );
    await flush();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(
      within(nav).getByText("This book has no table of contents."),
    ).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "Page 1" })).toBeNull();
    expect(document.querySelector("[data-reader-toc-tree]")).toBeNull();
    // A refusal is not an error the learner can retry away.
    expect(
      document.querySelector("[data-reader-toc-catalog-retry]"),
    ).toBeNull();
    expect(calls).toBe(1);

    const toggle = screen.getByRole("button", { name: "Table of contents" });
    fireEvent.click(toggle);
    fireEvent.click(toggle);
    await flush();
    expect(calls).toBe(1);
  });

  it("ignores a stale catalog answer after switching books", async () => {
    const otherBook = encodeReaderBookId("books", "unit/other.pdf");
    const otherCatalog = {
      kb_name: "books",
      document_key: "unit/other.pdf",
      page_count: 20,
      source: "tree_catalog",
      truncated: false,
      sections: [{ title: "另一章", level: 1, start_page: 1, end_page: 20 }],
    };
    let rejectFirst: ((error: unknown) => void) | undefined;
    const dataSource = new ExistingApiReaderDataSource(
      async () => RECORD,
      (ref) =>
        ref.documentKey === "unit/source.pdf"
          ? new Promise<unknown>((_, reject) => {
              rejectFirst = reject;
            })
          : Promise.resolve(otherCatalog),
    );
    const { rerender } = render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="stale-catalog"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    await waitFor(() => expect(rejectFirst).toBeDefined());

    rerender(
      <ReaderScreen
        bookId={otherBook}
        dataSource={dataSource}
        initialPageId="1"
        userId="stale-catalog"
      />,
    );
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    expect(
      await within(nav).findByRole("button", { name: "另一章" }),
    ).toBeInTheDocument();

    // The replaced book's request fails late; its failure belongs to that
    // book, not to the one the drawer is showing now.
    await act(async () => {
      rejectFirst?.(new TypeError("Failed to fetch"));
    });
    await waitFor(() =>
      expect(dataSource.tocCatalogFailed(BOOK_ID)).toBe(true),
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(
      document.querySelector("[data-reader-toc-catalog-error]"),
    ).toBeNull();
    expect(
      within(nav).getByRole("button", { name: "另一章" }),
    ).toBeInTheDocument();
  });

  it("renders a chapter without a page as plain text", async () => {
    const payload = {
      source: "tree_catalog",
      page_count: null,
      truncated: false,
      sections: [
        { title: "书稿", level: 1, start_page: null, end_page: null },
        { title: "安装", level: 2, start_page: null, end_page: null },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(payload)}
        initialPageId="1"
      />,
    );
    openDrawer();

    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    // A chapter the catalog cannot place on a page is a heading, not a
    // button that silently ignores the click.
    expect(await within(nav).findByText("书稿")).toBeInTheDocument();
    expect(within(nav).queryByRole("button", { name: "书稿" })).toBeNull();
    expect(within(nav).queryByRole("button", { name: "安装" })).toBeNull();
  });

  it("restores the new book's page when the book changes", async () => {
    const otherBook = encodeReaderBookId("books", "unit/other.pdf");
    const dataSource = sourceWith(CATALOG);
    const { rerender } = render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={dataSource}
        initialPageId="1"
        userId="book-change"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    fireEvent.change(pageInput(), { target: { value: "21" } });
    expect(pageInput().value).toBe("21");

    rerender(
      <ReaderScreen
        bookId={otherBook}
        dataSource={dataSource}
        initialPageId="1"
        userId="book-change"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    expect(pageInput().value).toBe("1");
  });

  it("keeps the full-page header to the book title while the drawer marks the chapter", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="chapter-line"
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));
    openDrawer();

    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    const chapter = await within(nav).findByRole("button", {
      name: "第一章 起点",
    });
    await waitFor(() =>
      expect(chapter).toHaveAttribute("aria-current", "location"),
    );
    // The book title is the only header line; the chapter stays in the drawer.
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(screen.getByRole("heading", { name: "合成书" })).toHaveAttribute(
      "title",
      "合成书",
    );
  });

  it("marks no chapter in front matter and marks the chapter after a page change", async () => {
    const pageCatalog = {
      kb_name: "books",
      document_key: "unit/source.pdf",
      page_count: 290,
      source: "tree_catalog",
      truncated: false,
      sections: [
        {
          title: "4G, LTE-Advanced Pro and The Road to 5G",
          level: 2,
          start_page: 1,
          end_page: 12,
        },
        {
          title: "CHAPTER 1 INTRODUCTION",
          level: 1,
          start_page: 13,
          end_page: 17,
        },
        {
          title: "1.1 1G AND 2G—VOICE-CENTRIC TECHNOLOGIES",
          level: 2,
          start_page: 13,
          end_page: 17,
        },
        {
          title: "CHAPTER 2 SPECTRUM REGULATION",
          level: 1,
          start_page: 18,
          end_page: 290,
        },
      ],
    };
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(pageCatalog)}
        initialPageId="1"
        userId="chapter-front-matter"
      />,
    );
    openDrawer();
    await waitFor(() => expect(pageLabel()).toBe("1/290"));

    const nav = screen.getByRole("navigation", { name: "Table of contents" });
    await within(nav).findByRole("button", { name: "CHAPTER 1 INTRODUCTION" });
    // The cover/front matter before the first chapter has no chapter name.
    expect(
      within(nav)
        .getAllByRole("button")
        .filter((button) => button.getAttribute("aria-current") === "location"),
    ).toHaveLength(0);

    fireEvent.change(pageInput(), { target: { value: "14" } });
    fireEvent.keyDown(pageInput(), { key: "Enter" });
    await waitFor(() => expect(pageLabel()).toBe("14/290"));
    await waitFor(() =>
      expect(
        within(nav).getByRole("button", { name: "CHAPTER 1 INTRODUCTION" }),
      ).toHaveAttribute("aria-current", "location"),
    );
    expect(
      within(nav).getByRole("button", {
        name: "1.1 1G AND 2G—VOICE-CENTRIC TECHNOLOGIES",
      }),
    ).toHaveAttribute("aria-current", "page");
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
  });

  it("keeps the side-panel header to the book title and the chapter in the drawer", async () => {
    render(
      <ReaderScreen
        bookId={BOOK_ID}
        dataSource={sourceWith(CATALOG)}
        initialPageId="1"
        userId="chapter-line-panel"
        compact
      />,
    );
    await waitFor(() => expect(pageLabel()).toBe("1/20"));

    // Open the drawer so the catalog really arrived; the header still keeps
    // its single title line in the narrow panel.
    fireEvent.click(screen.getByRole("button", { name: "Table of contents" }));
    const nav = await screen.findByRole("navigation", {
      name: "Table of contents",
    });
    const chapter = await within(nav).findByRole("button", {
      name: "第一章 起点",
    });
    await waitFor(() =>
      expect(chapter).toHaveAttribute("aria-current", "location"),
    );
    expect(document.querySelector("[data-reader-chapter]")).toBeNull();
    expect(screen.getByRole("heading", { name: "合成书" })).toHaveAttribute(
      "title",
      "合成书",
    );
  });
});
