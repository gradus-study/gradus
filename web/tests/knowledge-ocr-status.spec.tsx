// MIT-licensed project file (not derived from DeepTutor sources).
/** OCR status chips and review actions reflect each recognition state. */

import { createRef } from "react";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { LibraryPermissions } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import { OcrQueueFile, OcrQueueIndex } from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { initI18n } from "@/i18n/init";
import { rawBook, rawQueueFile } from "./knowledge-fixtures";
import { KB_ID, catalogWith, queueWith, renderList } from "./helpers/knowledge-ocr-queue";

initI18n("en");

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
});
