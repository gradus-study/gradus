// MIT-licensed project file (not derived from DeepTutor sources).
import type { ComponentProps } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";

import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookList } from "@/features/ui-layout/tm/knowledge/KnowledgeBookList";
import { initI18n } from "@/i18n/init";

import { rawBook, rawCatalog, rawLibrary } from "./knowledge-fixtures";

initI18n("en");

const catalog = KnowledgeCatalog.fromResponse(
  rawCatalog({
    total: 5,
    items: [
      rawBook({
        book_id: "b1",
        title: "Automatic Control",
        authors: ["Zhang Ming"],
        authors_et_al: true,
        edition: "3rd edition",
        ocr: { state: "running" },
      }),
      rawBook({
        book_id: "b2",
        title: "Linear Algebra",
        authors: ["Wang Li"],
        year: 2021,
        discipline: "math",
        ocr: { state: "done" },
      }),
    ],
    libraries: [rawLibrary({ book_count: 5 })],
    disciplines: [{ value: "math", count: 1 }],
  }),
  { isAdmin: false },
);

const rows = catalog.rows({ allTab: true, etAlLabel: "et al." });
const activeTab = catalog.tabs()[1];

function list(props: Partial<ComponentProps<typeof KnowledgeBookList>> = {}) {
  return (
    <KnowledgeBookList
      status="ready"
      catalog={catalog}
      rows={rows}
      activeTab={activeTab}
      idPrefix="kb"
      hasFilter={false}
      unavailableLibrary={false}
      canUploadHere={false}
      onOpen={vi.fn()}
      onLoadMore={vi.fn()}
      onRetry={vi.fn()}
      onClearFilters={vi.fn()}
      onNewLibrary={vi.fn()}
      onUpload={vi.fn()}
      {...props}
    />
  );
}

describe("KnowledgeBookList", () => {
  it("renders each row as one button whose readable name has title, people and state", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(list({ onOpen }));
    const row = screen.getByRole("button", {
      name: /Automatic Control, Zhang Ming et al\., Engineering, Textbooks, Recognising/,
    });

    expect(row).toBeInTheDocument();
    await user.tab();
    row.focus();
    await user.keyboard("{Enter}");
    expect(onOpen).toHaveBeenCalledWith(rows[0], row);
  });

  it("leaves out an unknown author and the edition number", () => {
    const sparse = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [
          rawBook({
            book_id: "b9",
            title: "Calculus",
            authors: ["unknown"],
            edition: "4",
            discipline: "math",
            ocr: { state: "done" },
          }),
        ],
        libraries: [rawLibrary({ book_count: 1 })],
      }),
      { isAdmin: false },
    );
    render(
      list({
        catalog: sparse,
        rows: sparse.rows({ allTab: true, etAlLabel: "et al." }),
        activeTab: sparse.tabs()[0],
      }),
    );

    const row = screen.getByRole("button", { name: /Calculus/ });
    expect(row).toHaveTextContent("Mathematics · Textbooks");
    expect(row.textContent).not.toMatch(/unknown|edition/i);
    expect(screen.queryByText(/^4$/)).not.toBeInTheDocument();
  });

  it("names the library only in the all-libraries view", () => {
    const { rerender } = render(list());
    expect(screen.getByRole("button", { name: /Automatic Control/ })).toHaveTextContent(
      "Textbooks",
    );

    rerender(list({ rows: catalog.rows({ allTab: false, etAlLabel: "et al." }) }));
    expect(
      screen.getByRole("button", { name: /Automatic Control/ }),
    ).not.toHaveTextContent("Textbooks");
  });

  it("shows a status only when recognition is abnormal", () => {
    render(list());
    expect(screen.queryByText("Recognised")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Linear Algebra/ }),
    ).not.toHaveTextContent("Recognised");

    const broken = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [rawBook({ book_id: "b7", ocr: { state: "failed" } })],
        libraries: [rawLibrary({ book_count: 1 })],
      }),
      { isAdmin: false },
    );
    render(
      list({
        catalog: broken,
        rows: broken.rows({ allTab: false }),
        activeTab: broken.tabs()[1],
      }),
    );
    expect(screen.getByText("Recognition failed")).toBeInTheDocument();
  });

  it("calls queued work recognising and keeps index markers off the rows", () => {
    const mixed = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 2,
        items: [
          rawBook({
            book_id: "b-queued",
            title: "Queued Book",
            ocr: { state: "queued" },
          }),
          rawBook({
            book_id: "b-unindexed",
            title: "Unindexed Book",
            indexed: false,
            ocr: { state: "excluded" },
          }),
        ],
        libraries: [rawLibrary({ book_count: 2 })],
      }),
      { isAdmin: false },
    );
    render(
      list({
        catalog: mixed,
        rows: mixed.rows({ allTab: false }),
        activeTab: mixed.tabs()[1],
      }),
    );

    expect(
      screen.getByRole("button", { name: /Queued Book.*Recognising/ }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/Queued for recognition/),
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Not indexed")).not.toBeInTheDocument();
    expect(
      screen.queryByText("Excluded from search"),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Unindexed Book/ }),
    ).not.toHaveTextContent(/Not indexed|Excluded from search|Recognising/);
  });

  it("appends nothing itself and leaves the load-more trigger in place", async () => {
    const user = userEvent.setup();
    const onLoadMore = vi.fn();
    render(list({ onLoadMore }));
    const more = screen.getByRole("button", { name: "Load more (3 left)" });
    await user.click(more);
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    expect(more).toHaveFocus();
  });

  it("offers upload only from an empty writable library", async () => {
    const user = userEvent.setup();
    const empty = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 0,
        libraries: [rawLibrary({ book_count: 0 })],
      }),
      { isAdmin: false },
    );
    const onUpload = vi.fn();
    render(
      list({
        catalog: empty,
        rows: [],
        activeTab: empty.tabs()[1],
        canUploadHere: true,
        onUpload,
      }),
    );
    expect(screen.getByText("No books in this library yet")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(onUpload).toHaveBeenCalledTimes(1);
  });

  it("distinguishes no match, no library and a failed request", () => {
    const noMatch = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 0,
        libraries: [rawLibrary({ book_count: 0 })],
      }),
      { isAdmin: false },
    );
    const { rerender } = render(
      list({ rows: [], hasFilter: true, catalog: noMatch }),
    );
    expect(screen.getByText("No books match these filters")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument();

    const none = KnowledgeCatalog.fromResponse(rawCatalog(), { isAdmin: false });
    rerender(
      list({ status: "ready", catalog: none, rows: [], hasFilter: false }),
    );
    expect(screen.getByText("No knowledge bases available")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New knowledge base" })).toBeInTheDocument();

    rerender(list({ status: "failed" }));
    expect(
      screen.getByText("Couldn't load the knowledge base. Try again."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("shows the unavailable message without an empty-library action", () => {
    const unavailable = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 0,
        libraries: [
          rawLibrary({
            available: false,
            book_count: 0,
          }),
        ],
      }),
      { isAdmin: false },
    );

    render(
      list({
        catalog: unavailable,
        rows: [],
        activeTab: unavailable.tabs()[1],
        unavailableLibrary: true,
        canUploadHere: true,
      }),
    );

    expect(
      screen.getByText("This knowledge base is temporarily unavailable. Try again later."),
    ).toBeInTheDocument();
    expect(screen.queryByText("No books in this library yet")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
  });

  it("does not call the shelf empty while a library cannot be opened", () => {
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({ total: 0, libraries: [rawLibrary({ available: false, book_count: 0 })] }),
      { isAdmin: false },
    );
    const { container } = render(list({ catalog, rows: [], activeTab: catalog.tabs()[0] }));

    expect(
      screen.getByText("Some knowledge bases are temporarily unavailable. Try again later."),
    ).toBeInTheDocument();
    expect(screen.queryByText("No books in this library yet")).not.toBeInTheDocument();
    expect(container.querySelector("[aria-live]")).toHaveTextContent("");
  });
});
