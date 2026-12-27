// MIT-licensed project file (not derived from DeepTutor sources).
/** OCR catalogue and queue states reconcile to one visible status. */

import { createRef } from "react";
import { render, screen } from "@testing-library/react";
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
});
