// MIT-licensed project file (not derived from DeepTutor sources).

import type { components } from "@/contracts/generated/api";

/**
 * The catalogue field the page joins the OCR queue on. Reading its type from
 * the generated contract keeps the fixtures honest: a field the server does
 * not send cannot be typed here.
 */
type ContractBook = components["schemas"]["CatalogBookModel"];

export interface RawLibraryOverrides {
  kb_id?: string;
  name?: string;
  source?: "admin" | "user";
  read_only?: boolean;
  available?: boolean;
  book_count?: number;
  ocr?: Partial<{
    done: number;
    partial: number;
    queued: number;
    running: number;
    failed: number;
  }>;
}

export function rawLibrary(overrides: RawLibraryOverrides = {}) {
  const { ocr, ...rest } = overrides;
  return {
    kb_id: "admin:kb:textbooks",
    name: "Textbooks",
    source: "admin" as const,
    read_only: true,
    available: true,
    book_count: 0,
    ocr: {
      done: 0,
      partial: 0,
      queued: 0,
      running: 0,
      failed: 0,
      ...ocr,
    },
    ...rest,
  };
}

export interface RawBookOverrides {
  book_id?: string;
  kb_id?: string;
  kb_name?: string;
  kb_source?: "admin" | "user";
  document_id?: string | null;
  path?: string | null;
  file_name?: string;
  sha256?: ContractBook["sha256"];
  title?: string;
  display_label?: string | null;
  subtitle?: string | null;
  authors?: string[];
  authors_et_al?: boolean;
  translators?: string[];
  edition?: string | null;
  year?: number | string | null;
  publisher?: string | null;
  isbn?: string | null;
  kind?: string;
  discipline?: string;
  page_count?: number | null;
  indexed?: boolean | null;
  ocr?: {
    state?: "queued" | "running" | "failed" | "partial" | "done" | "excluded";
    gap_pages?: number[] | null;
    error?: string | null;
    attempts?: number | null;
    updated_at?: number | null;
  };
}

export function rawBook(overrides: RawBookOverrides = {}) {
  const { ocr, ...rest } = overrides;
  return {
    book_id: "book-1",
    kb_id: "admin:kb:textbooks",
    kb_name: "Textbooks",
    kb_source: "admin" as const,
    document_id: "doc-control-1",
    path: "books/control.pdf",
    file_name: "control.pdf",
    sha256: null as string | null,
    title: "Automatic Control",
    display_label: null,
    subtitle: null,
    authors: ["Zhang Ming"],
    authors_et_al: false,
    translators: [],
    edition: null,
    year: 2021,
    publisher: null,
    isbn: null,
    kind: "book",
    language: "zh",
    discipline: "engineering",
    size: 1024,
    modified: 1,
    page_count: 420,
    indexed: true,
    ocr: {
      state: "done" as const,
      gap_pages: null,
      updated_at: 1,
      error: "parser said no",
      attempts: 3,
      ...ocr,
    },
    ...rest,
  };
}

export function rawCatalog(
  overrides: Partial<{
    total: number;
    offset: number;
    limit: number;
    items: ReturnType<typeof rawBook>[];
    libraries: ReturnType<typeof rawLibrary>[];
    disciplines: { value: string; count: number }[];
  }> = {},
) {
  return {
    total: 0,
    offset: 0,
    limit: 50,
    items: [],
    libraries: [],
    disciplines: [],
    ...overrides,
  };
}

export interface RawQueueOverrides {
  file_id?: string;
  kb_name?: string;
  sha256?: string;
  name?: string;
  state?: string;
  batch_id?: string | null;
  enqueued_at?: number;
  updated_at?: number;
  dispatched_at?: number | null;
  has_gaps?: boolean;
  gap_pages?: number[];
  replaces?: string | null;
  duplicate_of?: string | null;
  error?: string | null;
  attempts?: number;
}

export function rawQueueFile(overrides: RawQueueOverrides = {}) {
  return {
    file_id: "queue-file-1",
    kb_name: "Textbooks",
    sha256: "a".repeat(64),
    name: "control.pdf",
    state: "queued" as const,
    batch_id: "batch-1",
    enqueued_at: 1,
    updated_at: 2,
    dispatched_at: null,
    has_gaps: false,
    gap_pages: [],
    replaces: null,
    duplicate_of: null,
    ...overrides,
  };
}
