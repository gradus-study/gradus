// MIT-licensed project file (not derived from DeepTutor sources).

import { langForFilename } from "./code-languages";
import { extOf } from "../composer/file-kinds";
import { apiFetch, apiUrl } from "../http/client";
import { decodeReaderAttachmentId, type ReaderAttachmentRef } from "./attachment-id";

import { decodeReaderBookId } from "./book-id";
import { libraryFileMissing, rawFileUrl } from "./library-book";
import { originalState } from "./original-status";
import type {
  ReaderBook,
  ReaderDataSource,
  ReaderFileView,
  ReaderPage,
  ReaderPageRef,
  ReaderToc,
} from "./types";

export * from "./attachment-id";

type LibrarySlidesRef = {
  kind: "library";
  kbName: string;
  documentKey: string;
  documentId?: string;
  filename: string;
};

/**
 * Slides in a library, or null for any other book. A library has page images
 * and reflowed text of its PDFs only, so its slides are shown from the file.
 */
export function decodeLibrarySlidesId(id: string): LibrarySlidesRef | null {
  const ref = decodeReaderBookId(id);
  if (!ref || !/\.pptx?$/i.test(ref.documentKey)) return null;
  return { kind: "library", ...ref, filename: ref.documentKey.split("/").pop()! };
}

type FileRef = ReaderAttachmentRef | LibrarySlidesRef;
type StoredFileRef = Exclude<FileRef, { kind: "deleted" }>;
type SentFileRef = Extract<ReaderAttachmentRef, { kind: "file" }>;

const OFFICE = new Set([
  ".docx", ".docm", ".doc", ".pptx", ".pptm", ".ppt", ".xlsx", ".xlsm", ".xls",
]);
const IMAGE = new Set([
  ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".avif", ".svg",
]);
const TEXT = new Set([
  ".txt", ".text", ".log", ".csv", ".tsv", ".md", ".markdown", ".rst", ".asciidoc",
]);

type FileFormat = "pdf" | "office" | "image" | "text" | "other";

function formatOf(filename: string): FileFormat {
  const ext = extOf(filename);
  if (ext === ".pdf") return "pdf";
  if (OFFICE.has(ext)) return "office";
  if (IMAGE.has(ext)) return "image";
  return TEXT.has(ext) || langForFilename(filename) ? "text" : "other";
}

const FILE_VIEWS: Record<Exclude<FileFormat, "other">, ReaderFileView> = {
  pdf: "pdf",
  office: "pdf",
  image: "image",
  text: "text",
};

/** A long text file is cut here; the reader is for looking a passage up. */
const MAX_TEXT_CHARS = 500_000;

function escapeHtml(text: string): string {
  return text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/** Text files from Chinese Windows are often GB18030 rather than UTF-8. */
function decodeText(bytes: ArrayBuffer): string {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder("gb18030").decode(bytes);
  }
}

/** The server does not convert a file of this size; asking again changes nothing. */
class FileTooLarge extends Error {}

class ServerFailed extends Error {}

/** Whether the server had trouble of its own, so that the answer is not about the file. */
const isServerTrouble = (status: number) => status >= 500 || status === 429;

/** `fetch` rejects with a TypeError when there is no connection. */
export const failureOf = (error: unknown): "offline" | "failed" =>
  error instanceof TypeError ? "offline" : "failed";

/**
 * Presents one file a learner sent, or slides in a library, from the file itself.
 *
 * Unlike a library book it has no reflowed text or catalogue entry on the
 * server, and page images only for a PDF. `getBook` asks for the original on every opening, so
 * a file deleted meanwhile is reported instead of being drawn as empty pages.
 */
export class AttachmentReaderDataSource implements ReaderDataSource {
  readonly presentsFiles = true;

  /** Converted Office files; the browser keeps each until it is dropped here. */
  private readonly converted = new Map<string, { version: string; url: Promise<string> }>();
  private static readonly MAX_CONVERTED = 3;

  fileName(bookId: string): string {
    return AttachmentReaderDataSource.ref(bookId).filename;
  }

  async getBook(bookId: string, signal?: AbortSignal): Promise<ReaderBook> {
    const ref = AttachmentReaderDataSource.ref(bookId);
    if (ref.kind === "deleted") {
      return { id: bookId, title: ref.filename, unavailable: "deleted" };
    }
    const format = formatOf(ref.filename);
    const path = await AttachmentReaderDataSource.resolvePath(ref, signal);
    if (!path) {
      const unavailable =
        ref.kind === "library" ? await libraryFileMissing(ref, signal) : "deleted";
      return { id: bookId, title: ref.filename, unavailable };
    }
    const book: ReaderBook = {
      id: bookId,
      title: ref.filename,
      fileUrl: apiUrl(path),
      fileView: format === "other" ? undefined : FILE_VIEWS[format],
    };
    // The name is known either way, so a failure is described on the book
    // instead of thrown: the reader keeps its title above the message.
    try {
      const { status, version } = await originalState(path, signal);
      if (status === 404) {
        const unavailable = ref.kind === "library" ? await libraryFileMissing(ref, signal) : "deleted";
        return { ...book, fileUrl: undefined, unavailable };
      }
      if (isServerTrouble(status)) throw new ServerFailed();
      if (status >= 400 || format === "other") return { ...book, unavailable: "unreadable" };
      if (format === "pdf") {
        return { ...book, originalPdfUrl: book.fileUrl, hasPageImages: true };
      }
      if (format !== "office") return book;
      return { ...book, originalPdfUrl: await this.convertedUrl(bookId, path, version, signal) };
    } catch (error) {
      if (error instanceof FileTooLarge) return { ...book, unavailable: "tooLarge" };
      const hasFailed = error instanceof ServerFailed || error instanceof TypeError;
      return { ...book, unavailable: "unreadable", failure: hasFailed ? failureOf(error) : undefined };
    }
  }

  /** One page until PDF.js counts a document; anything else is one page. */
  async getToc(bookId: string): Promise<ReaderToc> {
    const ref = AttachmentReaderDataSource.ref(bookId);
    if (ref.kind === "deleted") return { bookId, pages: [], complete: true };
    const format = formatOf(ref.filename);
    return {
      bookId,
      pages: [AttachmentReaderDataSource.page("1")],
      complete: format !== "pdf" && format !== "office",
    };
  }

  async getPage(bookId: string, pageId: string): Promise<ReaderPage> {
    const ref = AttachmentReaderDataSource.ref(bookId);
    if (ref.kind === "deleted") throw new Error("The attachment was deleted");
    const page: ReaderPage = {
      ...AttachmentReaderDataSource.page(pageId),
      bookId,
      quality: "missing",
      blocks: [],
      imageUrl: null,
    };
    const format = formatOf(ref.filename);
    if (format === "image") {
      const path = await AttachmentReaderDataSource.resolvePath(ref);
      if (!path) throw new Error("The attachment was deleted");
      return { ...page, imageUrl: apiUrl(path) };
    }
    if (format === "pdf" && ref.kind === "file") {
      return { ...page, imageUrl: AttachmentReaderDataSource.pageImageUrl(ref, pageId) };
    }
    if (format !== "text") return page;
    const path = await AttachmentReaderDataSource.resolvePath(ref);
    if (!path) throw new Error("The attachment was deleted");
    const response = await apiFetch(path, { cache: "no-store" });
    if (!response.ok) throw new Error(`Attachment request failed (${response.status})`);
    const text = decodeText(await response.arrayBuffer()).slice(0, MAX_TEXT_CHARS);
    return {
      ...page,
      quality: "ok",
      blocks: [
        {
          id: "text",
          html: `<div style="white-space:pre-wrap;overflow-wrap:anywhere">${escapeHtml(text)}</div>`,
        },
      ],
    };
  }

  dispose(): void {
    for (const bookId of [...this.converted.keys()]) this.drop(bookId);
  }

  private convertedUrl(
    bookId: string,
    path: string,
    version: string,
    signal?: AbortSignal,
  ): Promise<string> {
    const known = this.converted.get(bookId);
    if (known?.version === version) return known.url;
    this.drop(bookId);
    const url = AttachmentReaderDataSource.convert(path, signal);
    this.converted.set(bookId, { version, url });
    // A failed conversion may succeed on the learner's next try.
    url.catch(() => {
      if (this.converted.get(bookId)?.url === url) this.converted.delete(bookId);
    });
    if (this.converted.size > AttachmentReaderDataSource.MAX_CONVERTED) {
      this.drop(this.converted.keys().next().value!);
    }
    return url;
  }

  private drop(bookId: string): void {
    const dropped = this.converted.get(bookId);
    this.converted.delete(bookId);
    void dropped?.url.then((url) => URL.revokeObjectURL(url), () => undefined);
  }

  private static async convert(path: string, signal?: AbortSignal): Promise<string> {
    const response = await apiFetch(
      `/api/file-preview/pdf?source=${encodeURIComponent(apiUrl(path))}`,
      { cache: "no-store", signal },
    );
    if (response.status === 413) throw new FileTooLarge();
    if (isServerTrouble(response.status)) throw new ServerFailed();
    if (!response.ok || !response.headers.get("content-type")?.includes("application/pdf")) {
      throw new Error(`Office conversion failed (${response.status})`);
    }
    return URL.createObjectURL(await response.blob());
  }

  private static async resolvePath(
    ref: StoredFileRef,
    signal?: AbortSignal,
  ): Promise<string | null> {
    if (ref.kind === "library") {
      const documentId =
        ref.documentId ||
        (await AttachmentReaderDataSource.lookupDocumentId(ref.kbName, ref.documentKey, signal));
      return documentId ? rawFileUrl(ref.kbName, documentId) : null;
    }
    return `/files/attachments/${[ref.sessionId, ref.attachmentId, ref.filename]
      .map(encodeURIComponent)
      .join("/")}`;
  }

  private static async lookupDocumentId(
    kbName: string,
    documentKey: string,
    signal?: AbortSignal,
  ): Promise<string | null> {
    const query = new URLSearchParams({ kb_name: kbName, offset: "0", limit: "10000" });
    const response = await apiFetch(`/api/kb-catalog/books?${query.toString()}`, { signal });
    if (!response.ok) {
      if (response.status === 403 || response.status === 404) return null;
      throw new Error(`Catalog lookup failed (${response.status})`);
    }
    const body = (await response.json()) as {
      items?: Array<{ document_key?: unknown; document_id?: unknown }>;
    };
    const match = body.items?.find((item) => item.document_key === documentKey);
    return typeof match?.document_id === "string" && match.document_id.trim()
      ? match.document_id.trim()
      : null;
  }

  private static pageImageUrl(
    ref: SentFileRef,
    pageId: string,
  ): string {
    const owner = [ref.sessionId, ref.attachmentId].map(encodeURIComponent).join("/");
    const query = new URLSearchParams({ filename: ref.filename });
    return apiUrl(
      `/files/attachments/${owner}/pages/${encodeURIComponent(pageId)}?${query.toString()}`,
    );
  }

  private static page(id: string): ReaderPageRef {
    return { id, title: "", chapterId: "", chapterTitle: "", index: Number(id) - 1 };
  }

  private static ref(bookId: string): FileRef {
    const ref = decodeReaderAttachmentId(bookId) ?? decodeLibrarySlidesId(bookId);
    if (!ref) throw new Error("Not an attachment");
    return ref;
  }
}
