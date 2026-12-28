// MIT-licensed project file (not derived from DeepTutor sources).
/** OCR pending rows retain review state when page details are incomplete. */

import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { LibraryPermissions } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookList } from "@/features/ui-layout/tm/knowledge/KnowledgeBookList";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { KnowledgeTabs } from "@/features/ui-layout/tm/knowledge/KnowledgeTabs";
import { KnowledgeBookRows, OcrQueueFile } from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { initI18n } from "@/i18n/init";
import { rawBook, rawQueueFile } from "./knowledge-fixtures";
import { KB_ID, catalogWith, queueWith, renderList } from "./helpers/knowledge-ocr-queue";

initI18n("en");

describe("KnowledgeBookList incremental OCR state", () => {
  it("renders no empty status container for an excluded row in the detail", () => {
    const catalog = catalogWith();
    const index = queueWith([rawQueueFile({ state: "excluded" })]);
    const [file] = index.entries(KB_ID);
    // The list's visibility rule applies to the detail's shared status.
    expect(index.statusFor(KB_ID, catalog.items[0])).toBeNull();

    const { container } = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], true)}
        queue={file.catalogStatus}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(container.querySelector(".kn-detail-status")).toBeNull();
    expect(screen.queryByText("Excluded")).not.toBeInTheDocument();
  });

  it("renders no empty status container for a plain ingested row in the detail", () => {
    const catalog = catalogWith();
    const index = queueWith([rawQueueFile({ state: "ingested" })]);
    const status = index.statusFor(KB_ID, catalog.items[0]);
    expect(status).toBeNull();

    const { container } = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], true)}
        queue={status}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(container.querySelector(".kn-detail-status")).toBeNull();
  });

  it("keeps the status container for a partial book", () => {
    const catalog = catalogWith([
      rawBook({ ocr: { state: "partial", gap_pages: [2] } }),
    ]);
    const index = queueWith([rawQueueFile({ state: "ingested" })]);
    const status = index.statusFor(KB_ID, catalog.items[0]);
    expect(status).toBeNull();

    const { container } = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], true)}
        queue={status}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(container.querySelector(".kn-detail-status")).not.toBeNull();
    expect(screen.getByText("1 page not recognised")).toBeInTheDocument();
  });

  it("shows the same count in the tab and the list", () => {
    const excludedBook = rawBook({
      book_id: "book-excluded",
      document_key: "books/extra.pdf",
      file_name: "extra.pdf",
      title: "Extra Book",
      ocr: { state: "excluded" },
    });
    const catalog = catalogWith([rawBook(), excludedBook], 2);
    const index = queueWith([
      rawQueueFile({
        file_id: "row-excluded",
        name: "extra.pdf",
        state: "excluded",
      }),
    ]);
    const merged = KnowledgeBookRows.build(catalog, index, { allTab: false });
    render(
      <>
        <KnowledgeTabs
          tabs={catalog.tabs()}
          activeId={KB_ID}
          onSelect={vi.fn()}
          idPrefix="kb"
        />
        <KnowledgeBookList
          status="ready"
          catalog={catalog}
          rows={merged.rows}
          pendingRows={merged.pending}
          activeTab={catalog.tabs()[1]}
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
        />
      </>,
    );

    const tab = screen.getByRole("tab", { name: /Textbooks/ });
    expect(within(tab).getByText("2")).toHaveClass("kn-tab-count");
    // The list's live count reads the same number the tab shows.
    expect(screen.getByText("2 books")).toBeInTheDocument();
    expect(screen.getByText("Extra Book")).toBeInTheDocument();
    expect(screen.queryByText("Excluded")).not.toBeInTheDocument();
  });

  it("keeps a partial book's badge when the queue has a duplicate row", () => {
    renderList(
      catalogWith([rawBook({ ocr: { state: "partial", gap_pages: [2] } })]),
      queueWith([
        rawQueueFile({
          file_id: "dup",
          name: "dup.pdf",
          state: "ingested",
          duplicate_of: "control.pdf",
        }),
      ]),
    );

    expect(screen.getByText("1 page not recognised")).toBeInTheDocument();
    expect(
      screen.queryByText("Duplicate of an existing file"),
    ).not.toBeInTheDocument();
  });

  it("treats has_gaps without a page list as review work, not a zero", () => {
    const [row] = OcrQueueFile.list(KB_ID, {
      files: [
        rawQueueFile({ state: "ingested", has_gaps: true, gap_pages: [] }),
      ],
    });

    expect(row.needsReview).toBe(true);
    expect(row.gapCount).toBe(0);
    expect(row.tone).toBe("warning");
    expect(row.catalogStatus.gapReview).toBe(true);
  });

  it("keeps the review entry when gaps arrive without a page list", async () => {
    const user = userEvent.setup();
    const onOpenReview = vi.fn();
    renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({ state: "ingested", has_gaps: true, gap_pages: [] }),
      ]),
      { onOpenReview },
    );

    const review = screen.getByRole("button", { name: "Pages to review" });
    expect(review).toHaveClass("kn-status-action");
    expect(review).toHaveAttribute("data-tone", "warning");
    expect(screen.queryByText(/\d+ pages to review/)).not.toBeInTheDocument();
    await user.click(review);
    expect(onOpenReview).toHaveBeenCalledTimes(1);
  });

  it("ignores a duplicate queue row and shows no notice on the book", () => {
    const view = renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({
          file_id: "dup",
          name: "dup.pdf",
          state: "ingested",
          duplicate_of: "control.pdf",
        }),
      ]),
    );

    expect(screen.queryByText("dup.pdf")).not.toBeInTheDocument();
    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
    expect(
      screen.queryByText("Duplicate of an existing file"),
    ).not.toBeInTheDocument();
    expect(view.merged.pending).toHaveLength(0);
  });
});
