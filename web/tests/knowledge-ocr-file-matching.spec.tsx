// MIT-licensed project file (not derived from DeepTutor sources).
/** OCR queue rows match catalogue books by digest and normalized file name. */

import { createRef } from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import {
  KnowledgeCatalog, LibraryPermissions,
} from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookDetail } from "@/features/ui-layout/tm/knowledge/KnowledgeBookDetail";
import {
  KnowledgeBookRows, OcrQueueFile, OcrQueueIndex,
} from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { initI18n } from "@/i18n/init";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "./knowledge-fixtures";
import { KB_ID, catalogWith, queueWith, renderList } from "./helpers/knowledge-ocr-queue";

initI18n("en");

describe("KnowledgeBookList incremental OCR state", () => {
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
