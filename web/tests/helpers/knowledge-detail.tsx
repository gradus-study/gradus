import { KnowledgeCatalog } from "@/features/ui-layout/tm/knowledge/catalog-model";
import { initI18n } from "@/i18n/init";
import { rawBook, rawCatalog, rawLibrary } from "../knowledge-fixtures";

export const device = { desktop: true };

initI18n("en");

export function ownCatalog() {
  return KnowledgeCatalog.fromResponse(
    rawCatalog({
      items: [
        rawBook({
          book_id: "b1",
          kb_id: "user:kb:mine",
          kb_name: "Mine",
          kb_source: "user",
          document_key: "raw/control.pdf",
          file_name: "control.pdf",
          title: "Automatic Control",
          display_label: "Automatic Control: Principles",
          subtitle: "A first course",
          authors: ["Zhang Ming"],
          authors_et_al: true,
          translators: ["Li Hua"],
          edition: "3rd edition",
          year: 2021,
          publisher: "Science Press",
          isbn: "978-7-03-000000-0",
          discipline: "engineering",
          page_count: 420,
          indexed: false,
          ocr: {
            state: "partial",
            gap_pages: [3, 4],
            error: "parser said no",
            attempts: 3,
          },
        }),
      ],
      libraries: [
        rawLibrary({
          kb_id: "user:kb:mine",
          name: "Mine",
          source: "user",
          read_only: false,
          book_count: 1,
        }),
      ],
    }),
    { isAdmin: false },
  );
}

export function deviceModule() {
  return {
    useDevice: () => ({
      device: device.desktop ? "desktop" : "mobile",
      isMobile: !device.desktop,
      isTablet: false,
      isDesktop: device.desktop,
      isCompact: !device.desktop,
    }),
  };
}
