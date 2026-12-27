// MIT-licensed project file (not derived from DeepTutor sources).

import {
  AttachmentReaderDataSource,
  decodeLibrarySlidesId,
  decodeReaderAttachmentId,
} from "@/core/reading/attachment-file";
import { ExistingApiReaderDataSource } from "@/core/reading/library-book";
import { SynthReaderDataSource } from "./synth";
import type { ReaderDataSource } from "@/core/reading/types";

export const READER_SOURCE_PARAM = "source";
export const READER_SYNTH_VALUE = "synth";

type SearchLike = Pick<URLSearchParams, "get"> | null | undefined;

function envRequestsSynth(): boolean {
  return process.env.NEXT_PUBLIC_READER_SOURCE?.trim().toLowerCase() === READER_SYNTH_VALUE;
}

/**
 * The synthetic demo book is a development aid, not a production surface.
 *
 * It is selectable when either:
 *   - the build explicitly opts in with NEXT_PUBLIC_READER_SOURCE=synth, or
 *   - this is not a production build (NODE_ENV !== "production"), in which
 *     case `?source=synth` turns it on for a single link.
 *
 * In a production build without the explicit env switch, `?source=synth` is
 * ignored and every link uses the real API. Next inlines both env values at
 * build time, so the gate is fixed in the shipped bundle.
 */
export function isSynthReader(search: SearchLike): boolean {
  if (envRequestsSynth()) return true;
  if (process.env.NODE_ENV === "production") return false;
  return search?.get(READER_SOURCE_PARAM)?.trim().toLowerCase() === READER_SYNTH_VALUE;
}

/**
 * Source instances are shared for the lifetime of the page. They hold only
 * caches keyed by book, and a stable identity is what lets the reader's page
 * cache survive a route remount. Creating one per component mount would make
 * every remount refetch pages from the `no-store` source-page endpoint.
 */
let existingApiSource: ExistingApiReaderDataSource | null = null;
let attachmentSource: AttachmentReaderDataSource | null = null;
let synthSource: SynthReaderDataSource | null = null;

export function createReaderDataSource(
  search: SearchLike,
  bookId = "",
): ReaderDataSource {
  if (decodeReaderAttachmentId(bookId)) {
    attachmentSource ??= new AttachmentReaderDataSource();
    return attachmentSource;
  }
  if (isSynthReader(search)) {
    synthSource ??= new SynthReaderDataSource();
    return synthSource;
  }
  if (decodeLibrarySlidesId(bookId)) {
    attachmentSource ??= new AttachmentReaderDataSource();
    return attachmentSource;
  }
  existingApiSource ??= new ExistingApiReaderDataSource();
  return existingApiSource;
}
