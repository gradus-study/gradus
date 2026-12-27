import { vi } from "vitest";
import { KnowledgeCatalogClient } from "@/features/ui-layout/tm/knowledge/catalog-api";
import { initI18n } from "@/i18n/init";
import type { FetchHandler } from "./boundary";
import { signedIn, stubFetchWithAuth } from "./auth-status";
import {
  type RawBookOverrides, type RawLibraryOverrides, rawBook, rawCatalog, rawLibrary, rawQueueFile,
} from "../knowledge-fixtures";
import type { CatalogQuery } from "@/features/ui-layout/tm/knowledge/catalog-model";

export const nav = {
  kbName: null as string | null,
  search: "",
  pathname: "/knowledge-bases",
  replace: vi.fn(),
  push: vi.fn(),
};
export const auth = { isAdmin: false };
export const queue = { list: vi.fn(), remove: vi.fn() };

/**
 * The catalogue endpoint scopes both `items` and `total` by the request
 * query. The page's mock has to do the same, or a missing book proves
 * nothing: it may simply belong to another library or fail the search.
 */
export function scopedCatalog(
  payload: ReturnType<typeof rawCatalog>,
  query: Pick<
    CatalogQuery,
    "kbId" | "search" | "discipline" | "offset" | "limit"
  >,
) {
  const term = query.search.trim().toLowerCase();
  const items = payload.items.filter((book) => {
    if (query.kbId && book.kb_id !== query.kbId) return false;
    if (query.discipline && book.discipline !== query.discipline) {
      return false;
    }
    if (!term) return true;
    return [
      book.title,
      book.file_name,
      book.authors.join(" "),
      book.isbn ?? "",
    ]
      .join(" ")
      .toLowerCase()
      .includes(term);
  });
  const offset = query.offset ?? 0;
  const limit = query.limit ?? 50;
  return {
    ...payload,
    total: items.length,
    offset,
    limit,
    items: items.slice(offset, offset + limit),
  };
}

export const MINE_KB = "user:kb:mine";
export const TEXTBOOKS_KB = "admin:kb:textbooks";

export function mineLibrary(overrides: RawLibraryOverrides = {}) {
  return rawLibrary({
    kb_id: MINE_KB,
    name: "Mine",
    source: "user",
    read_only: false,
    ...overrides,
  });
}

export function textbooksLibrary(overrides: RawLibraryOverrides = {}) {
  return rawLibrary({
    kb_id: TEXTBOOKS_KB,
    name: "Textbooks",
    ...overrides,
  });
}

export function failedMineBook(overrides: RawBookOverrides = {}) {
  return rawBook({
    book_id: "mine-book",
    kb_id: MINE_KB,
    kb_name: "Mine",
    kb_source: "user",
    document_key: "books/mine.pdf",
    file_name: "mine.pdf",
    title: "Mine Handbook",
    ocr: { state: "failed" },
    ...overrides,
  });
}

export function otherMineBook(overrides: RawBookOverrides = {}) {
  return rawBook({
    book_id: "mine-other",
    kb_id: MINE_KB,
    kb_name: "Mine",
    kb_source: "user",
    document_key: "books/other.pdf",
    file_name: "other.pdf",
    title: "Other Mine Book",
    ...overrides,
  });
}

export function textbooksBook(overrides: RawBookOverrides = {}) {
  return rawBook({
    book_id: "textbook-book",
    kb_id: TEXTBOOKS_KB,
    kb_name: "Textbooks",
    document_key: "books/textbook.pdf",
    file_name: "textbook.pdf",
    title: "Textbooks Manual",
    ...overrides,
  });
}

export function failedMineQueue() {
  return {
    files: [
      rawQueueFile({
        file_id: "row-failed",
        kb_name: "Mine",
        name: "mine.pdf",
        state: "failed_or_manual",
      }),
    ],
  };
}

export const response = rawCatalog({
  total: 1,
  items: [rawBook({ book_id: "b1" })],
  libraries: [
    rawLibrary({ kb_id: "admin:kb:textbooks", name: "Textbooks", book_count: 1 }),
    rawLibrary({
      kb_id: "user:kb:mine",
      name: "Mine",
      source: "user",
      read_only: false,
      book_count: 1,
    }),
  ],
});

export function resetRouteState() {
  nav.kbName = null;
  nav.search = "";
  nav.pathname = "/knowledge-bases";
  nav.replace.mockReset();
  auth.isAdmin = false;
  serveRoute(() => undefined);
  queue.list.mockReset();
  queue.list.mockResolvedValue({ files: [] });
  queue.remove.mockReset();
  queue.remove.mockResolvedValue(undefined);
  vi.spyOn(KnowledgeCatalogClient, "list").mockImplementation(async (query) =>
    scopedCatalog(response, query),
  );
  vi.spyOn(KnowledgeCatalogClient, "bookPresence")
    .mockReset()
    .mockResolvedValue(null);
}

export function navigationModule() {
  return {
    useRouter: () => ({ replace: nav.replace, push: nav.push }),
    usePathname: () => nav.pathname,
    useSearchParams: () => new URLSearchParams(nav.search),
    useParams: () => (nav.kbName ? { kbName: nav.kbName } : {}),
  };
}

/**
 * The page reads the account from `/api/auth/status`; `auth.isAdmin` decides
 * its role. Every other request goes to `rest`, which answers `{}` by default.
 */
export function serveRoute(rest: FetchHandler) {
  return stubFetchWithAuth(
    () => signedIn({ role: auth.isAdmin ? "admin" : "user" }),
    rest,
  );
}

export function deviceModule() {
  return {
    useDevice: () => ({
      device: "desktop",
      isMobile: false,
      isTablet: false,
      isDesktop: true,
      isCompact: false,
    }),
  };
}

export function queueModule() {
  return { OcrQueueClient: queue };
}

initI18n("en");
