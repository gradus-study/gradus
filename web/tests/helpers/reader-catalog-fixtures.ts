// MIT-licensed project file (not derived from DeepTutor sources).
import { cleanup, fireEvent, screen } from "@testing-library/react";
import { afterEach } from "vitest";

import { initI18n } from "@/i18n/init";
import {
  encodeReaderBookId,
  ExistingApiReaderDataSource,
  ReaderBookCatalog,
  type CatalogBookRecord,
  type ReaderCatalogToc,
} from "@/lib/reader";
import { settleReaderPages } from "./reader";

initI18n("en");

export const BOOK_ID = encodeReaderBookId("books", "unit/source.pdf");

export const RECORD: CatalogBookRecord = {
  kbName: "books",
  documentKey: "unit/source.pdf",
  documentId: "doc-source-1",
  title: "合成书",
  authors: [],
  language: null,
  pageCount: 20,
};

export const CATALOG = {
  kb_name: "books",
  document_key: "unit/source.pdf",
  page_count: 20,
  source: "tree_catalog",
  truncated: false,
  sections: [
    { title: "第一章 起点", level: 1, start_page: 1, end_page: 8 },
    { title: "第一节 概念", level: 2, start_page: 1, end_page: 4 },
    { title: "第二节 方法", level: 2, start_page: 5, end_page: 8 },
    { title: "第二章 进阶", level: 1, start_page: 10, end_page: 20 },
    { title: "第三节 应用", level: 2, start_page: 10, end_page: 20 },
  ],
};

export const LONG_CATALOG = {
  kb_name: "books",
  document_key: "unit/source.pdf",
  page_count: 290,
  source: "tree_catalog",
  truncated: false,
  sections: [
    { title: "第一章 起点", level: 1, start_page: 1, end_page: 99 },
    { title: "第一节 概念", level: 2, start_page: 1, end_page: 99 },
    { title: "第二章 进阶", level: 1, start_page: 100, end_page: 290 },
    { title: "第二节 方法", level: 2, start_page: 100, end_page: 290 },
  ],
};

export function sourceWith(
  payload: unknown,
  loadCatalog: () => Promise<CatalogBookRecord> = async () => RECORD,
) {
  return new ExistingApiReaderDataSource(loadCatalog, async () => payload);
}

export function parsed(payload: unknown): ReaderCatalogToc {
  const catalog = ReaderBookCatalog.fromPayload(payload);
  if (!catalog) throw new Error("fixture must yield a catalog");
  return catalog;
}

export function setupReaderDrawerCleanup(): void {
  afterEach(async () => {
    await settleReaderPages();
    cleanup();
  });
}

export function pageLabel(): string | null {
  const input = document.querySelector<HTMLInputElement>(
    "[data-reader-page-input]",
  );
  const total =
    document.querySelector("[data-reader-page-total]")?.textContent ?? "";
  if (!input) return null;
  return `${input.value}/${total.replace("/", "").trim()}`;
}

export function pageInput(): HTMLInputElement {
  return screen.getByRole("textbox", {
    name: "Page number",
  }) as HTMLInputElement;
}

export function openDrawer(): void {
  fireEvent.click(screen.getByRole("button", { name: "Table of contents" }));
}
