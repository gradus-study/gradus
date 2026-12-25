// MIT-licensed project file (not derived from DeepTutor sources).

import { activeWorkspaceId, scopedUrl } from "../workspace";

export const READER_HOME = "/learning/reader";

/** A page to open in the reader. */
export interface ReaderTabTarget {
  bookId: string;
  pageId: string;
  citedPageId?: string | null;
  /** Adapter override; `synth` selects the synthetic demo book. */
  source?: string | null;
  /** Human label for the tab strip and view transitions. */
  label?: string | null;
}

/** The Gradus reader opens a knowledge-base document at a page. */
export function readerPageRoute(
  bookId: string,
  pageId?: string | null,
  options: { source?: string | null; workspaceId?: string } = {},
): string {
  const query = new URLSearchParams();
  if (pageId?.trim()) query.set("page", pageId.trim());
  if (options.source?.trim()) query.set("source", options.source.trim());
  const suffix = query.size ? `?${query.toString()}` : "";
  const path = `${READER_HOME}/${encodeURIComponent(bookId.trim())}${suffix}`;
  const workspaceId = options.workspaceId ?? activeWorkspaceId();
  return workspaceId ? scopedUrl(path, workspaceId) : path;
}

/** The full-screen reader route for a book and the page a citation names. */
export function readerTargetRoute(target: ReaderTabTarget): string {
  return readerPageRoute(target.bookId, target.citedPageId || target.pageId, {
    source: target.source,
  });
}
