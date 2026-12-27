import type { ComponentProps } from "react";
import { render } from "@testing-library/react";
import { vi } from "vitest";
import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { KnowledgeBookList } from "@/features/ui-layout/tm/knowledge/KnowledgeBookList";
import {
  KnowledgeBookRows, OcrQueueFile, OcrQueueIndex,
} from "@/features/ui-layout/tm/knowledge/ocr-queue-model";
import { rawBook, rawCatalog, rawLibrary, rawQueueFile } from "../knowledge-fixtures";

export const KB_ID = "admin:kb:textbooks";

export function catalogWith(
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

export function queueWith(
  files: ReturnType<typeof rawQueueFile>[],
): OcrQueueIndex {
  return OcrQueueIndex.fromEntries(OcrQueueFile.list(KB_ID, { files }));
}

export function renderList(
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
