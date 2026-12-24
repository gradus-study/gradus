// MIT-licensed project file (not derived from DeepTutor sources).
import type { ComponentProps } from "react";
import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";

import {
  KnowledgeCatalog,
  LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookList } from "@/features/ui-layout/tm/knowledge/KnowledgeBookList";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { KnowledgeTabs } from "@/features/ui-layout/tm/knowledge/KnowledgeTabs";
import {
  KnowledgeBookRows,
  OcrQueueFile,
  OcrQueueIndex,
} from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { initI18n } from "@/i18n/init";

import {
  rawBook,
  rawCatalog,
  rawLibrary,
  rawQueueFile,
} from "./knowledge-fixtures";

initI18n("en");

const KB_ID = "admin:kb:textbooks";

function catalogWith(
  items: ReturnType<typeof rawBook>[] = [rawBook()],
  bookCount = items.length,
  snapshotAt?: number,
) {
  return KnowledgeCatalog.fromResponse(
    rawCatalog({
      total: bookCount,
      items,
      libraries: [
        rawLibrary({
          kb_id: KB_ID,
          name: "Textbooks",
          book_count: bookCount,
        }),
      ],
    }),
    { isAdmin: true, snapshotAt },
  );
}

function queueWith(
  files: ReturnType<typeof rawQueueFile>[],
): OcrQueueIndex {
  return OcrQueueIndex.fromEntries(OcrQueueFile.list(KB_ID, { files }));
}

function renderList(
  catalog: KnowledgeCatalog,
  index: OcrQueueIndex,
  props: Partial<ComponentProps<typeof KnowledgeBookList>> = {},
) {
  const merged = KnowledgeBookRows.build(catalog, index, {
    allTab: false,
    etAlLabel: "et al.",
  });
  const view = render(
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
      {...props}
    />,
  );
  return { ...view, merged };
}

describe("KnowledgeBookList incremental OCR state", () => {
  it("shows the queued chip and when recognition will start", () => {
    renderList(catalogWith(), queueWith([rawQueueFile({ state: "queued" })]));

    expect(screen.getByText("Queued for recognition")).toBeInTheDocument();
    expect(
      screen.getByText("Recognition starts in about 1 minute."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: /Automatic Control.*Queued for recognition/,
      }),
    ).toBeInTheDocument();
  });

  it("shows Recognising for a running row", () => {
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "ocr_running" })]),
    );

    expect(screen.getByText("Recognising")).toBeInTheDocument();
    expect(screen.queryByText("Queued for recognition")).not.toBeInTheDocument();
  });

  it("renders no empty hint or subtitle element for a running row", () => {
    const view = renderList(
      catalogWith([], 0),
      queueWith([
        rawQueueFile({
          file_id: "synthesised-running",
          name: "合成识别中的书.pdf",
          state: "ocr_running",
        }),
      ]),
    );

    const row = view.container.querySelector(".kn-row-item");
    expect(row).not.toBeNull();
    const scope = within(row as HTMLElement);
    expect(scope.getByText("Recognising")).toHaveClass("kn-status");
    // The running state has no hint text, so no hint, subtitle or empty side
    // container may sit under the title.
    expect(row?.querySelector(".kn-row-hint")).toBeNull();
    expect(row?.querySelector(".kn-row-meta")).toBeNull();
    expect(row?.querySelector(".kn-row-error")).toBeNull();
    expect(row?.querySelector(".kn-row-side")).toBeNull();
    expect(row?.querySelectorAll(".kn-status")).toHaveLength(1);
  });

  it("keeps a finished row quiet and turns gaps into a review button", async () => {
    const user = userEvent.setup();
    const onOpenReview = vi.fn();
    const catalog = catalogWith();
    const finished = renderList(
      catalog,
      queueWith([rawQueueFile({ state: "ingested" })]),
    );

    expect(screen.queryByText("Recognising")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /pages to review/ }),
    ).not.toBeInTheDocument();
    finished.unmount();

    renderList(
      catalog,
      queueWith([
        rawQueueFile({
          state: "ingested",
          has_gaps: true,
          gap_pages: [3, 4],
        }),
      ]),
      { onOpenReview },
    );

    const review = screen.getByRole("button", { name: "2 pages to review" });
    expect(review).toHaveClass("kn-status-action");
    await user.click(review);
    expect(onOpenReview).toHaveBeenCalledTimes(1);
    expect(onOpenReview.mock.calls[0][0].book.fileName).toBe("control.pdf");
  });

  it("shows pages to review as plain status without a review handler", async () => {
    const user = userEvent.setup();
    renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({
          state: "ingested",
          has_gaps: true,
          gap_pages: [3, 4],
        }),
      ]),
    );

    const review = screen.getByText("2 pages to review");
    expect(review).toHaveClass("kn-status");
    expect(review).not.toHaveClass("kn-status-action");
    expect(review).toHaveAttribute("data-tone", "warning");
    expect(
      screen.queryByRole("button", { name: "2 pages to review" }),
    ).not.toBeInTheDocument();
    await user.tab();
    expect(document.activeElement).not.toBe(review);
  });

  it("pluralises the pages-to-review count", () => {
    const one = renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({
          state: "ingested",
          has_gaps: true,
          gap_pages: [7],
        }),
      ]),
    );

    expect(screen.getByText("1 page to review")).toBeInTheDocument();
    expect(screen.queryByText("1 pages to review")).not.toBeInTheDocument();
    one.unmount();

    renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({
          state: "ingested",
          has_gaps: true,
          gap_pages: [7, 8, 9],
        }),
      ]),
    );

    expect(screen.getByText("3 pages to review")).toBeInTheDocument();
  });

  it("merges a partial book and its review entry into one row chip", () => {
    const cases = [
      { gaps: [7], label: "1 page not recognised" },
      { gaps: [7, 8, 9], label: "3 pages not recognised" },
    ];
    for (const { gaps, label } of cases) {
      const view = renderList(
        catalogWith([
          rawBook({ ocr: { state: "partial", gap_pages: gaps } }),
        ]),
        queueWith([
          rawQueueFile({
            state: "ingested",
            has_gaps: true,
            gap_pages: gaps,
          }),
        ]),
        { onOpenReview: vi.fn() },
      );

      expect(view.container.querySelectorAll(".kn-status"), label).toHaveLength(
        1,
      );
      expect(screen.getByText(label)).toBeInTheDocument();
      expect(screen.queryByText(/pages to review/)).not.toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: label }),
        "the merged chip keeps the review entry",
      ).toHaveClass("kn-status-action");
      view.unmount();
    }
  });

  it("merges a partial book and its review entry into one detail chip", () => {
    const cases = [
      { gaps: [7], label: "1 page not recognised" },
      { gaps: [7, 8, 9], label: "3 pages not recognised" },
    ];
    for (const { gaps, label } of cases) {
      const catalog = catalogWith([
        rawBook({ ocr: { state: "partial", gap_pages: gaps } }),
      ]);
      const index = queueWith([
        rawQueueFile({
          state: "ingested",
          has_gaps: true,
          gap_pages: gaps,
        }),
      ]);
      const status = index.statusFor(KB_ID, catalog.items[0]);
      const { container, unmount } = render(
        <KnowledgeBookDetail
          book={catalog.items[0]}
          library={catalog.libraries[0]}
          permissions={new LibraryPermissions(catalog.libraries[0], true)}
          queue={status}
          returnFocusRef={createRef<HTMLElement>()}
          onClose={vi.fn()}
          onDeleted={vi.fn()}
          onOpenReview={vi.fn()}
        />,
      );

      expect(container.querySelectorAll(".kn-status"), label).toHaveLength(1);
      expect(screen.getByText(label)).toBeInTheDocument();
      expect(
        screen.getByText(
          "Some pages weren't recognised; their text may be missing.",
        ),
        "the explanation sentence stays",
      ).toBeInTheDocument();
      expect(screen.queryByText(/pages to review/)).not.toBeInTheDocument();
      unmount();
    }
  });

  it("keeps the plain sentence when a partial book has no gap count", () => {
    const catalog = catalogWith([
      rawBook({ ocr: { state: "partial", gap_pages: null } }),
    ]);
    const alone = renderList(catalog, OcrQueueIndex.empty());

    expect(alone.container.querySelectorAll(".kn-status")).toHaveLength(1);
    expect(screen.getByText("Some pages not recognised")).toBeInTheDocument();
    alone.unmount();

    const view = renderList(
      catalog,
      queueWith([
        rawQueueFile({ state: "ingested", has_gaps: true, gap_pages: [] }),
      ]),
      { onOpenReview: vi.fn() },
    );

    expect(view.container.querySelectorAll(".kn-status")).toHaveLength(1);
    expect(screen.getByText("Some pages not recognised")).toBeInTheDocument();
    expect(screen.queryByText(/pages to review/)).not.toBeInTheDocument();
    view.unmount();

    const detail = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], true)}
        queue={null}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(detail.container.querySelectorAll(".kn-status")).toHaveLength(1);
    expect(screen.getByText("Some pages not recognised")).toBeInTheDocument();
  });

  it("shows at most one chip for every other book state", () => {
    const cases = [
      { ocr: { state: "done" as const }, queue: null },
      { ocr: { state: "excluded" as const }, queue: null },
      { ocr: { state: "queued" as const }, queue: null },
      { ocr: { state: "running" as const }, queue: null },
      { ocr: { state: "failed" as const }, queue: null },
      { ocr: { state: "partial" as const }, queue: null },
      { ocr: { state: "done" as const }, queue: "queued" as const },
      { ocr: { state: "running" as const }, queue: "ocr_running" as const },
      {
        ocr: { state: "failed" as const },
        queue: "failed_or_manual" as const,
      },
      { ocr: { state: "done" as const }, queue: "ingested" as const },
      { ocr: { state: "done" as const }, queue: "future_state" as const },
    ];

    for (const { ocr, queue } of cases) {
      const gaps = queue === "ingested" ? [4] : [];
      const catalog = catalogWith([rawBook({ ocr })]);
      const index = queue
        ? queueWith([
            rawQueueFile({
              state: queue,
              has_gaps: gaps.length > 0,
              gap_pages: gaps,
            }),
          ])
        : OcrQueueIndex.empty();
      const view = renderList(catalog, index);

      expect(
        view.container.querySelectorAll(".kn-status").length,
        JSON.stringify({ ocr, queue }),
      ).toBeLessThanOrEqual(1);
      view.unmount();

      const detail = render(
        <KnowledgeBookDetail
          book={catalog.items[0]}
          library={catalog.libraries[0]}
          permissions={new LibraryPermissions(catalog.libraries[0], true)}
          queue={queue ? index.statusFor(KB_ID, catalog.items[0]) : null}
          returnFocusRef={createRef<HTMLElement>()}
          onClose={vi.fn()}
          onDeleted={vi.fn()}
        />,
      );
      expect(
        detail.container.querySelectorAll(".kn-status").length,
        `detail ${JSON.stringify({ ocr, queue })}`,
      ).toBeLessThanOrEqual(1);
      detail.unmount();
    }
  });

  it("shows the same queue chip in the detail panel", () => {
    const catalog = catalogWith();
    const [file] = OcrQueueFile.list(KB_ID, {
      files: [rawQueueFile({ state: "failed_or_manual" })],
    });
    render(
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

    const chip = screen.getByText("Recognition failed");
    expect(chip).toHaveClass("kn-status");
    expect(chip).toHaveAttribute("data-tone", "failed");
  });

  it("says a queued, running or failed state once when the queue repeats it", () => {
    const cases = [
      {
        ocr: "queued" as const,
        queue: "queued" as const,
        label: "Queued for recognition",
        other: "Recognising",
      },
      {
        ocr: "running" as const,
        queue: "ocr_running" as const,
        label: "Recognising",
        other: "Queued for recognition",
      },
      {
        ocr: "failed" as const,
        queue: "failed_or_manual" as const,
        label: "Recognition failed",
        other: "Recognising",
      },
    ];

    for (const { ocr, queue, label, other } of cases) {
      const view = renderList(
        catalogWith([rawBook({ ocr: { state: ocr } })]),
        queueWith([rawQueueFile({ state: queue })]),
      );

      expect(screen.getAllByText(label), `${ocr} chip`).toHaveLength(1);
      expect(
        view.container.querySelectorAll(".kn-status"),
        `${ocr} chip count`,
      ).toHaveLength(1);
      if (other !== label) {
        expect(
          screen.queryByText(other),
          `${ocr} must not say ${other}`,
        ).not.toBeInTheDocument();
      }
      const trigger = screen.getByRole("button", {
        name: /Automatic Control/,
      });
      const aria = trigger.getAttribute("aria-label") ?? "";
      // The role name is the row's one place for state: it names it once.
      expect(aria.split(label), `${ocr} aria-label`).toHaveLength(2);
      view.unmount();
    }
  });

  it("keeps the catalogue chip when no queue row restates it", () => {
    const cases = [
      { state: "queued" as const, label: "Recognising" },
      { state: "running" as const, label: "Recognising" },
      { state: "failed" as const, label: "Recognition failed" },
    ];

    for (const { state, label } of cases) {
      const view = renderList(
        catalogWith([rawBook({ ocr: { state } })]),
        OcrQueueIndex.empty(),
      );

      expect(screen.getAllByText(label), state).toHaveLength(1);
      expect(
        view.container.querySelectorAll(".kn-status"),
        state,
      ).toHaveLength(1);
      view.unmount();
    }
  });

  it("lets an ingested row settle a stale failed or running catalogue chip", () => {
    const cases = [
      { ocr: "failed" as const, stale: "Recognition failed" },
      { ocr: "running" as const, stale: "Recognising" },
    ];

    for (const { ocr, stale } of cases) {
      const view = renderList(
        catalogWith([rawBook({ ocr: { state: ocr } })]),
        queueWith([rawQueueFile({ state: "ingested" })]),
      );

      expect(screen.queryByText(stale), ocr).not.toBeInTheDocument();
      expect(
        view.container.querySelectorAll(".kn-status"),
        `${ocr} has no stale chip`,
      ).toHaveLength(0);
      view.unmount();
    }
  });

  it("turns an ingested row with gaps into the only chip over a stale failure", () => {
    const view = renderList(
      catalogWith([rawBook({ ocr: { state: "failed" } })]),
      queueWith([
        rawQueueFile({
          state: "ingested",
          has_gaps: true,
          gap_pages: [4, 5],
        }),
      ]),
    );

    expect(screen.queryByText("Recognition failed")).not.toBeInTheDocument();
    expect(screen.getByText("2 pages to review")).toBeInTheDocument();
    expect(view.container.querySelectorAll(".kn-status")).toHaveLength(1);
  });

  it("shows one chip in the detail when the queue repeats the catalogue state", () => {
    const catalog = catalogWith([rawBook({ ocr: { state: "failed" } })]);
    const [file] = OcrQueueFile.list(KB_ID, {
      files: [rawQueueFile({ state: "failed_or_manual" })],
    });
    render(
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

    expect(screen.getAllByText("Recognition failed")).toHaveLength(1);
    expect(
      screen.getByText(
        "Text recognition failed, so this book can't be opened.",
      ),
    ).toBeInTheDocument();
  });

  it("lets a running queue row drive the detail chip and explanation", () => {
    // The catalogue still says failed while the queue says the new file is
    // being recognised. The newer queue row owns the chip, so it must own the
    // sentence too.
    const catalog = catalogWith([rawBook({ ocr: { state: "failed" } })]);
    const [file] = OcrQueueFile.list(KB_ID, {
      files: [rawQueueFile({ state: "ocr_running" })],
    });
    render(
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

    expect(screen.getByText("Recognising")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Recognition is still running. Text search may be incomplete until it finishes.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Recognition failed"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(
        "Text recognition failed, so this book can't be opened.",
      ),
    ).not.toBeInTheDocument();
  });

  it("lets an ingested row settle a stale failure in the detail", () => {
    const catalog = catalogWith([rawBook({ ocr: { state: "failed" } })]);
    const index = queueWith([rawQueueFile({ state: "ingested" })]);
    const status = index.statusFor(KB_ID, catalog.items[0]);
    const queueState = index.stateFor(KB_ID, catalog.items[0]);
    const { container } = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], true)}
        queue={status}
        queueState={queueState}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
      />,
    );

    expect(container.querySelector(".kn-detail-status")).toBeNull();
    expect(screen.queryByText("Recognition failed")).not.toBeInTheDocument();
    expect(
      screen.queryByText(
        "Text recognition failed, so this book can't be opened.",
      ),
    ).not.toBeInTheDocument();
  });

  it("keeps a partial badge beside the queue chip in the detail", () => {
    const catalog = catalogWith([
      rawBook({ ocr: { state: "partial", gap_pages: [2] } }),
    ]);
    const [file] = OcrQueueFile.list(KB_ID, {
      files: [rawQueueFile({ state: "queued" })],
    });
    render(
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

    expect(screen.getByText("1 page not recognised")).toBeInTheDocument();
    expect(screen.getByText("Queued for recognition")).toBeInTheDocument();
  });

  it("offers re-upload in the detail panel for a failed row", async () => {
    const user = userEvent.setup();
    const onReupload = vi.fn();
    const catalog = catalogWith();
    const [file] = OcrQueueFile.list(KB_ID, {
      files: [rawQueueFile({ state: "failed_or_manual" })],
    });
    const view = render(
      <KnowledgeBookDetail
        book={catalog.items[0]}
        library={catalog.libraries[0]}
        permissions={new LibraryPermissions(catalog.libraries[0], true)}
        queue={file.catalogStatus}
        returnFocusRef={createRef<HTMLElement>()}
        onClose={vi.fn()}
        onDeleted={vi.fn()}
        onReupload={onReupload}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Re-upload" }));
    expect(onReupload).toHaveBeenCalledTimes(1);
    view.unmount();

    render(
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
    expect(
      screen.queryByRole("button", { name: "Re-upload" }),
    ).not.toBeInTheDocument();
  });

  it("renders no chip for a queue state this client does not know", () => {
    const view = renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "future_state" })]),
    );

    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
    expect(view.container.querySelector(".kn-status")).toBeNull();
    expect(screen.queryByText("Recognised")).not.toBeInTheDocument();
    expect(screen.queryByText(/pages to review/)).not.toBeInTheDocument();
  });

  it("pairs a failed row with Re-upload and only offers it when allowed", async () => {
    const user = userEvent.setup();
    const onReupload = vi.fn();
    const catalog = catalogWith();
    const view = renderList(
      catalog,
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onReupload },
    );

    expect(screen.getByText("Recognition failed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Re-upload" }));
    expect(onReupload).toHaveBeenCalledTimes(1);
    expect(onReupload.mock.calls[0][0].book.fileName).toBe("control.pdf");
    view.unmount();

    renderList(
      catalog,
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onReupload, canReupload: () => false },
    );
    expect(
      screen.queryByRole("button", { name: "Re-upload" }),
    ).not.toBeInTheDocument();
  });

  it("opens the detail from anywhere on the row", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const view = renderList(catalogWith(), queueWith([]), { onOpen });

    const row = view.container.querySelector(".kn-row") as HTMLElement;
    expect(row).not.toBeNull();
    const rowButton = within(row).getByRole("button", {
      name: /Automatic Control/,
    });
    await user.click(row);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpen.mock.calls[0][1]).toBe(rowButton);
  });

  it("does not open the detail when Re-upload is clicked", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onReupload = vi.fn();
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onOpen, onReupload },
    );

    await user.click(screen.getByRole("button", { name: "Re-upload" }));
    expect(onReupload).toHaveBeenCalledTimes(1);
    expect(onOpen).not.toHaveBeenCalled();
  });

  it("confirms before deleting a failed upload from the row", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onDeleteFailed = vi.fn().mockResolvedValue(undefined);
    const view = renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onOpen, onDeleteFailed },
    );

    const trigger = screen.getByRole("button", {
      name: "Delete this failed upload",
    });
    expect(trigger).toHaveTextContent("Delete");
    await user.click(trigger);

    expect(onDeleteFailed).not.toHaveBeenCalled();
    expect(
      screen.getByText(
        'Delete "Automatic Control" from the OCR queue?',
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onDeleteFailed).not.toHaveBeenCalled();
    expect(
      screen.queryByText(
        'Delete "Automatic Control" from the OCR queue?',
      ),
    ).not.toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDeleteFailed).toHaveBeenCalledTimes(1);
    expect(onDeleteFailed.mock.calls[0][0].book.fileName).toBe("control.pdf");
    expect(onOpen).not.toHaveBeenCalled();
    view.unmount();

    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onDeleteFailed, canDeleteFailed: () => false },
    );
    expect(
      screen.queryByRole("button", { name: "Delete this failed upload" }),
    ).not.toBeInTheDocument();
  });

  it("cancels the row confirmation on Escape and returns focus to Delete", async () => {
    const user = userEvent.setup();
    const onDeleteFailed = vi.fn().mockResolvedValue(undefined);
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onDeleteFailed },
    );

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();

    await user.keyboard("{Escape}");

    expect(
      screen.queryByText(
        'Delete "Automatic Control" from the OCR queue?',
      ),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    ).toHaveFocus();
    expect(onDeleteFailed).not.toHaveBeenCalled();
  });

  it("shows Delete failed only when the delete request itself fails", async () => {
    const user = userEvent.setup();
    const onDeleteFailed = vi.fn().mockRejectedValue(new Error("405"));
    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
      { onDeleteFailed },
    );

    await user.click(
      screen.getByRole("button", { name: "Delete this failed upload" }),
    );
    await user.click(screen.getByRole("button", { name: "Delete" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("Delete failed");
  });

  it("opens the detail with Enter or Space on the focused row", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    renderList(catalogWith(), queueWith([]), { onOpen });

    const row = screen.getByRole("button", { name: /Automatic Control/ });
    row.focus();
    await user.keyboard("{Enter}");
    expect(onOpen).toHaveBeenCalledTimes(1);

    onOpen.mockClear();
    await user.keyboard(" ");
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("shows an admin error line only when the server sent one", () => {
    const withError = renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({
          state: "failed_or_manual",
          error: "parser said no",
        }),
      ]),
    );
    const line = screen.getByText("parser said no");
    expect(line).toHaveClass("kn-row-error");
    expect(line).toHaveAttribute("title", "parser said no");
    withError.unmount();

    renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "failed_or_manual" })]),
    );
    expect(screen.queryByText("parser said no")).not.toBeInTheDocument();
  });

  it("puts a just-queued file the catalogue has not listed at the top", () => {
    const catalog = catalogWith();
    const view = renderList(
      catalog,
      queueWith([
        rawQueueFile({
          file_id: "fresh",
          name: "fresh.pdf",
          state: "queued",
          updated_at: 20,
        }),
      ]),
    );

    expect(view.merged.pending).toHaveLength(1);
    const first = view.container.querySelector(".kn-row-item");
    expect(first).toHaveTextContent("fresh.pdf");
    expect(first).toHaveTextContent("Queued for recognition");
    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
  });

  it("still lists a pending upload when the catalogue has no books yet", () => {
    const catalog = catalogWith([], 0);
    renderList(
      catalog,
      queueWith([
        rawQueueFile({
          file_id: "fresh",
          name: "fresh.pdf",
          state: "ocr_running",
        }),
      ]),
    );

    expect(
      screen.queryByText("No books in this library yet"),
    ).not.toBeInTheDocument();
    expect(screen.getByText("fresh.pdf")).toBeInTheDocument();
    expect(screen.getByText("Recognising")).toBeInTheDocument();
  });

  it("keeps a just-uploaded row inside the tab's own library", () => {
    const index = OcrQueueIndex.fromEntries([
      ...OcrQueueFile.list(KB_ID, {
        files: [
          rawQueueFile({ file_id: "here", name: "here.pdf", state: "queued" }),
        ],
      }),
      ...OcrQueueFile.list("admin:kb:elsewhere", {
        files: [
          rawQueueFile({
            file_id: "there",
            name: "there.pdf",
            state: "queued",
          }),
        ],
      }),
    ]);
    const catalog = catalogWith();

    const scoped = KnowledgeBookRows.build(catalog, index, {
      allTab: false,
      kbId: KB_ID,
    });
    expect(scoped.pending.map((row) => row.title)).toEqual(["here.pdf"]);

    const all = KnowledgeBookRows.build(catalog, index, { allTab: true });
    expect(all.pending.map((row) => row.title).sort()).toEqual([
      "here.pdf",
      "there.pdf",
    ]);
  });

  it("lists an excluded book exactly as the catalogue does", () => {
    const view = renderList(
      catalogWith(),
      queueWith([rawQueueFile({ state: "excluded" })]),
    );

    expect(view.merged.rows).toHaveLength(1);
    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
    expect(view.container.querySelector(".kn-status")).toBeNull();
    expect(screen.queryByText("Excluded")).not.toBeInTheDocument();
  });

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

  it("does not describe the row with a duplicate notice", () => {
    renderList(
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

    const trigger = screen.getByRole("button", { name: /Automatic Control/ });
    expect(trigger).not.toHaveAccessibleDescription(
      "Duplicate of an existing file",
    );
  });

  it("keeps a duplicate row from becoming a pending upload across polls", () => {
    const kbId = KB_ID;
    const duplicate = () =>
      rawQueueFile({
        file_id: "dup",
        name: "dup.pdf",
        state: "ingested",
        duplicate_of: "control.pdf",
      });
    const index = OcrQueueIndex.fromEntries(
      OcrQueueFile.list(kbId, { files: [duplicate()] }),
    );
    const catalog = catalogWith();
    const first = KnowledgeBookRows.build(catalog, index, { allTab: false });
    expect(first.rows[0].queueStatus).toBeNull();

    // Poll 2 and poll 3 send the same row again; it never becomes its own row.
    let reread = index;
    for (const poll of [2, 3]) {
      reread = reread.merged([
        [kbId, OcrQueueFile.list(kbId, { files: [duplicate()] })],
      ]);
      expect(reread.all(), `poll ${poll}`).toHaveLength(1);
      const next = KnowledgeBookRows.build(catalog, reread, {
        allTab: false,
      });
      expect(next.rows[0].queueStatus, `poll ${poll}`).toBeNull();
      expect(next.pending, `poll ${poll}`).toHaveLength(0);
    }

    // Once the server drops the row, the book still has no status.
    const cleared = reread.merged([[kbId, []]]);
    expect(
      KnowledgeBookRows.build(catalog, cleared, { allTab: false }).rows[0]
        .queueStatus,
    ).toBeNull();
  });

  it("renders no duplicate note or empty status in the detail", () => {
    const catalog = catalogWith();
    const index = queueWith([
      rawQueueFile({
        file_id: "dup",
        name: "dup.pdf",
        state: "ingested",
        duplicate_of: "control.pdf",
      }),
    ]);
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

    expect(
      screen.queryByText("Duplicate of an existing file"),
    ).not.toBeInTheDocument();
    expect(container.querySelector(".kn-detail-status")).toBeNull();
  });

  it("does not pin a queue row for a book on a page not loaded yet", () => {
    const libraries = [
      rawLibrary({ kb_id: KB_ID, name: "Textbooks", book_count: 2 }),
    ];
    const secondBook = rawBook({
      book_id: "book-2",
      document_key: "books/second.pdf",
      file_name: "second.pdf",
      title: "Second Book",
    });
    const firstPage = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 2,
        items: [rawBook()],
        libraries,
      }),
      { isAdmin: true, snapshotAt: 5_000 },
    );
    const secondPage = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 2,
        offset: 1,
        items: [secondBook],
        libraries,
      }),
      { isAdmin: true, snapshotAt: 6_000 },
    );
    const index = queueWith([
      rawQueueFile({
        file_id: "second-row",
        name: "second.pdf",
        state: "failed_or_manual",
        enqueued_at: 1,
        updated_at: 2,
      }),
    ]);

    const before = renderList(firstPage, index);
    expect(before.merged.pending).toHaveLength(0);
    expect(screen.queryByText("second.pdf")).not.toBeInTheDocument();
    before.unmount();

    const view = renderList(firstPage.appended(secondPage), index);
    expect(view.merged.pending).toHaveLength(0);
    expect(view.merged.rows).toHaveLength(2);
    expect(view.merged.rows[1].queueStatus?.state).toBe("failed_or_manual");
    const first = view.container.querySelector(".kn-row-item");
    expect(first).toHaveTextContent("Automatic Control");
  });

  it("pins a queue row created after a partial catalogue was read", () => {
    const firstPage = catalogWith([rawBook()], 2, 1_000);
    const index = queueWith([
      rawQueueFile({
        file_id: "fresh",
        name: "fresh.pdf",
        state: "queued",
        enqueued_at: 2,
      }),
    ]);

    const built = KnowledgeBookRows.build(firstPage, index, {
      allTab: false,
      kbId: KB_ID,
    });

    expect(built.pending).toHaveLength(1);
    expect(built.pending[0].title).toBe("fresh.pdf");
  });

  it("ages a pending upload on the server clock, not a skewed browser clock", () => {
    vi.useFakeTimers();
    // The browser thinks it is far in the future; the catalogue's server
    // clock (`Date` header, epoch ms) and `enqueued_at` (epoch seconds) stay
    // on the server's clock.
    vi.setSystemTime(new Date("2031-01-01T00:00:00Z"));
    try {
      const page = KnowledgeCatalog.fromResponse(
        {
          ...rawCatalog({
            total: 2,
            items: [rawBook()],
            libraries: [
              rawLibrary({ kb_id: KB_ID, name: "Textbooks", book_count: 2 }),
            ],
          }),
          serverAt: 1_000,
        },
        { isAdmin: true },
      );
      const index = queueWith([
        rawQueueFile({
          file_id: "fresh",
          name: "fresh.pdf",
          state: "queued",
          enqueued_at: 2,
        }),
      ]);

      expect(page.snapshotAt).toBe(1_000);
      const built = KnowledgeBookRows.build(page, index, {
        allTab: false,
        kbId: KB_ID,
      });

      expect(built.pending).toHaveLength(1);
      expect(built.pending[0].title).toBe("fresh.pdf");
    } finally {
      vi.useRealTimers();
    }
  });

  it("lets the newest row win, even when an older one is excluded", () => {
    const view = renderList(
      catalogWith(),
      queueWith([
        rawQueueFile({ file_id: "old", state: "excluded", updated_at: 1 }),
        rawQueueFile({
          file_id: "new",
          state: "ingested",
          has_gaps: true,
          gap_pages: [1],
          updated_at: 9,
          enqueued_at: 2,
        }),
      ]),
    );

    expect(screen.getByText("Automatic Control")).toBeInTheDocument();
    expect(view.merged.rows).toHaveLength(1);
    expect(view.merged.rows[0].queueStatus?.state).toBe("ingested");
    expect(screen.queryByText("Excluded")).not.toBeInTheDocument();
  });

  it("matches a book by sha256 before the file name", () => {
    const book = rawBook({
      file_name: "renamed.pdf",
      document_key: "books/renamed.pdf",
      sha256: "b".repeat(64),
    });
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [book],
        libraries: [
          rawLibrary({ kb_id: KB_ID, name: "Textbooks", book_count: 1 }),
        ],
      }),
      { isAdmin: true },
    );
    const row = rawQueueFile({
      file_id: "by-sha",
      name: "control.pdf",
      sha256: "b".repeat(64),
      state: "ocr_running",
    });
    const index = queueWith([row]);

    expect(index.match(KB_ID, catalog.items[0])?.fileId).toBe("by-sha");

    const view = renderList(catalog, index);
    expect(view.merged.pending).toHaveLength(0);
    expect(screen.getByText("Recognising")).toBeInTheDocument();
  });

  it("only falls back to a file name when the row has no digest", () => {
    const catalog = catalogWith([rawBook({ sha256: "b".repeat(64) })]);
    const book = catalog.items[0];

    // Same name, another digest: this row belongs to an older file, so the
    // new book must not take its queue state.
    const older = queueWith([
      rawQueueFile({
        name: "control.pdf",
        sha256: "c".repeat(64),
        state: "failed_or_manual",
      }),
    ]);
    expect(older.match(KB_ID, book)).toBeNull();
    expect(
      KnowledgeBookRows.build(catalog, older, { allTab: false }).rows[0]
        .queueStatus,
    ).toBeNull();

    // A row without a digest can still answer for the name.
    const withoutDigest = queueWith([
      rawQueueFile({
        name: "control.pdf",
        sha256: "",
        state: "failed_or_manual",
      }),
    ]);
    expect(withoutDigest.match(KB_ID, book)?.state).toBe(
      "failed_or_manual",
    );

    // The same digest matches even when the file was renamed.
    const sameDigest = queueWith([
      rawQueueFile({
        name: "renamed.pdf",
        sha256: "b".repeat(64),
        state: "ocr_running",
      }),
    ]);
    expect(sameDigest.match(KB_ID, book)?.fileId).toBe("queue-file-1");
  });

  it("matches file names case-insensitively after NFC normalisation", () => {
    const book = rawBook({
      file_name: "Café.PDF".normalize("NFC"),
      document_key: "books/Café.PDF".normalize("NFC"),
    });
    const catalog = KnowledgeCatalog.fromResponse(
      rawCatalog({
        total: 1,
        items: [book],
        libraries: [
          rawLibrary({ kb_id: KB_ID, name: "Textbooks", book_count: 1 }),
        ],
      }),
      { isAdmin: true },
    );
    const row = rawQueueFile({
      name: "cafe\u0301.pdf".normalize("NFD"),
      state: "queued",
    });
    const index = queueWith([row]);

    expect(index.match(KB_ID, catalog.items[0])?.fileId).toBe(
      "queue-file-1",
    );
  });
});
