// MIT-licensed project file (not derived from DeepTutor sources).
/** Where the reader or the browser opens what the marks in an answer refer to. */
import { encodeReaderAttachmentId } from "../reading/attachment-id";
import { encodeReaderBookId } from "../reading/book-id";
import { readerTargetRoute, type ReaderTabTarget } from "../reading/reader-target";
import { sourcesOf, type Source } from "./sources";

/** Where one citation marker leads, whichever surface handles it. */
export type CitationResolution =
  | { kind: "web"; href: string }
  | { kind: "book"; href: string; target: ReaderTabTarget };

function resolutionOf(source: Source): CitationResolution {
  if (source.kind === "web") return { kind: "web", href: source.url };
  const pageId = String(source.page);
  const target: ReaderTabTarget = {
    bookId: source.kind === "file"
      ? encodeReaderAttachmentId(source.attachment)
      : encodeReaderBookId(source.library, source.document, source.documentId),
    pageId,
    citedPageId: pageId,
    label: source.title,
  };
  return { kind: "book", href: readerTargetRoute(target), target };
}

/**
 * Resolves a turn's citation markers to one destination each.
 *
 * The link's `href` and the click's destination both come from `resolve()`, so
 * a marker can never open one place and look like another.
 */
export class CitationResolver {
  private constructor(
    private readonly resolutions: ReadonlyMap<string, CitationResolution>,
  ) {}

  static fromEvents(...from: Parameters<typeof sourcesOf>): CitationResolver {
    return new CitationResolver(new Map(Object.entries(sourcesOf(...from))
      .map(([mark, source]) => [mark, resolutionOf(source)])));
  }

  /** The destination a marker names, or null when this turn does not name it. */
  resolve(id: string): CitationResolution | null {
    const key = String(id ?? "").trim();
    return key ? this.resolutions.get(key) ?? null : null;
  }

  /** The book-page targets only, keyed by marker. */
  bookTargets(): ReadonlyMap<string, ReaderTabTarget> {
    return new Map([...this.resolutions].flatMap(([mark, resolution]) =>
      resolution.kind === "book" ? [[mark, resolution.target]] : []));
  }
}
