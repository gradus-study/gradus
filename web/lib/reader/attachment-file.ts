// MIT-licensed project file (not derived from DeepTutor sources).

import { langForFilename } from "@/lib/code-languages";
import { extOf } from "@/lib/doc-attachments";
import { apiFetch, apiUrl } from "@/lib/api";

import { decodeReaderBookId } from "./book-id";
import { libraryFileMissing, rawFileUrl } from "./existing-api";
import { decodeIdParts, encodeIdParts } from "./id-parts";
import { originalState } from "./original-status";
import type {
  ReaderBook,
  ReaderDataSource,
  ReaderFileView,
  ReaderPage,
  ReaderPageRef,
  ReaderToc,
} from "./types";

/**
 * A file the learner sent in a conversation, as the reader route names it.
 *
 * `kind: "deleted"` is the server's answer that no message of the
 * conversation has the file any more; only its name is left to show.
 */
export type ReaderAttachmentRef =
  | { kind: "file"; sessionId: string; attachmentId: string; filename: string }
  | { kind: "deleted"; filename: string };

const FILE_PREFIX = "att1";
const DELETED_PREFIX = "gone1";

export function encodeReaderAttachmentId(ref: ReaderAttachmentRef): string {
  return ref.kind === "file"
    ? encodeIdParts(FILE_PREFIX, [ref.sessionId, ref.attachmentId, ref.filename])
    : encodeIdParts(DELETED_PREFIX, [ref.filename]);
}

export function decodeReaderAttachmentId(id: string): ReaderAttachmentRef | null {
  const file = decodeIdParts(id, FILE_PREFIX, 3);
  if (file) {
    const [sessionId, attachmentId, filename] = file;
    return { kind: "file", sessionId, attachmentId, filename };
  }
  const deleted = decodeIdParts(id, DELETED_PREFIX, 1);
  return deleted ? { kind: "deleted", filename: deleted[0] } : null;
}

type LibrarySlidesRef = {
  kind: "library";
  kbName: string;
  documentKey: string;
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

  async getBook(bookId: string): Promise<ReaderBook> {
    const ref = AttachmentReaderDataSource.ref(bookId);
    if (ref.kind === "deleted") {
      return { id: bookId, title: ref.filename, unavailable: "deleted" };
    }
    const path = AttachmentReaderDataSource.path(ref);
    const format = formatOf(ref.filename);
    const book: ReaderBook = {
      id: bookId,
      title: ref.filename,
      fileUrl: apiUrl(path),
      fileView: format === "other" ? undefined : FILE_VIEWS[format],
    };
    // The name is known either way, so a failure is described on the book
    // instead of thrown: the reader keeps its title above the message.
    try {
      const { status, version } = await originalState(path);
      if (status === 404) {
        const unavailable = ref.kind === "library" ? await libraryFileMissing(ref) : "deleted";
        return { ...book, fileUrl: undefined, unavailable };
      }
      if (status >= 400 || format === "other") return { ...book, unavailable: "unreadable" };
      if (format === "pdf") {
        return { ...book, originalPdfUrl: book.fileUrl, hasPageImages: true };
      }
      if (format !== "office") return book;
      return { ...book, originalPdfUrl: await this.convertedUrl(bookId, path, version) };
    } catch (error) {
      return { ...book, unavailable: error instanceof FileTooLarge ? "tooLarge" : "unreadable" };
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
    const path = AttachmentReaderDataSource.path(ref);
    const format = formatOf(ref.filename);
    if (format === "image") return { ...page, imageUrl: apiUrl(path) };
    if (format === "pdf" && ref.kind === "file") {
      return { ...page, imageUrl: AttachmentReaderDataSource.pageImageUrl(ref, pageId) };
    }
    if (format !== "text") return page;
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

  private convertedUrl(bookId: string, path: string, version: string): Promise<string> {
    const known = this.converted.get(bookId);
    if (known?.version === version) return known.url;
    this.drop(bookId);
    const url = AttachmentReaderDataSource.convert(path);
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

  private static async convert(path: string): Promise<string> {
    const response = await apiFetch(
      `/api/file-preview/pdf?source=${encodeURIComponent(apiUrl(path))}`,
      { cache: "no-store" },
    );
    if (response.status === 413) throw new FileTooLarge();
    if (!response.ok || !response.headers.get("content-type")?.includes("application/pdf")) {
      throw new Error(`Office conversion failed (${response.status})`);
    }
    return URL.createObjectURL(await response.blob());
  }

  private static path(ref: StoredFileRef): string {
    if (ref.kind === "library") return rawFileUrl(ref.kbName, ref.documentKey);
    return `/files/attachments/${[ref.sessionId, ref.attachmentId, ref.filename]
      .map(encodeURIComponent)
      .join("/")}`;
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
