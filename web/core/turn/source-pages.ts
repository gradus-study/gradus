// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/mastery-source-pages.ts.
/**
 * Source pages a Mastery tutor chose to show, read off the wire.
 *
 * Both carriers, the `sources` stream event and the presenting tool's own
 * result, hold the same rows, so one validator decides what may be fetched.
 */

import type { StreamEvent } from "./protocol";
import { isMasteryCapability } from "./mastery-capability";
import { toolResultPayload } from "./tool-event";

export type PresentedPage = { title: string; preview_url: string };

/**
 * Authenticated requests must stay on the exact native source-page route.
 * Exported so every caller that builds or accepts a page URL applies one rule.
 */
export function isNativeSourcePageUrl(value: string): boolean {
  if (!/^\/api\/knowledge-bases\/[A-Za-z0-9_%.-]+\/source-page\?/.test(value)) {
    return false;
  }
  const parsed = new URL(value, "https://source.invalid");
  return parsed.pathname === value.split("?")[0];
}

/** Pages marked for explicit display; private inspection rows are dropped. */
export function presentedPagesFromSources(sources: unknown): PresentedPage[] {
  if (!Array.isArray(sources)) return [];
  const pages: PresentedPage[] = [];
  for (const source of sources) {
    if (!source || typeof source !== "object") continue;
    if (source.presentation !== "teaching" && source.presentation !== "reveal") continue;
    const { title, preview_url } = source;
    if (typeof title !== "string" || typeof preview_url !== "string" ||
        !isNativeSourcePageUrl(preview_url)) continue;
    pages.push({ title, preview_url });
  }
  return pages;
}

/** The pages a `rag` tool result presented at its own call, if it did. */
export function presentedPagesOfToolResult(event: StreamEvent): PresentedPage[] {
  if (event.type !== "tool_result") return [];
  return presentedPagesFromSources(toolResultPayload(event.metadata, "presented_sources"));
}

/** The pages an answer presented that are not in ``placed``, for below the answer. */
export function presentedPagesLeft(
  events: StreamEvent[], placed: ReadonlySet<string>,
): PresentedPage[] {
  const pages = new Map<string, PresentedPage>();
  for (const event of events) {
    if (
      event.type !== "sources" ||
      (event.source !== "chat" && !isMasteryCapability(event.source))
    )
      continue;
    for (const page of presentedPagesFromSources(event.metadata.sources)) {
      // A page already shown at its tool call is not stacked again below.
      if (!placed.has(page.preview_url)) pages.set(page.preview_url, page);
    }
  }
  return [...pages.values()].slice(0, 12);
}
