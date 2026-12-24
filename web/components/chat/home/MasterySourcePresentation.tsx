"use client";
// Modified by the Gradus project, 2026.

import { useTranslation } from "react-i18next";
import type { StreamEvent } from "@/features/chat/model/protocol";
import { apiUrl } from "@/lib/api";
import {
  ChatImageGalleryProvider,
  useChatImageGallery,
} from "@/components/chat/ChatImageGallery";
import ImagePreview from "@/components/chat/preview/previewers/ImagePreview";
import { useBinarySource } from "@/components/chat/preview/previewers/useBinarySource";
import { isMasteryCapability } from "@/lib/mastery-capability";
import { presentedPagesFromSources, type PresentedPage } from "@/lib/mastery-source-pages";

type Page = PresentedPage;

function presentedPages(events: StreamEvent[], placed: ReadonlySet<string>): Page[] {
  const pages = new Map<string, Page>();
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

function SourcePage({ page }: { page: Page }) {
  const { t } = useTranslation();
  const gallery = useChatImageGallery();
  // The source-page route now renders WebP; the hook labels the blob with the
  // response's own Content-Type, and this is only the fallback for a response
  // that omits it.
  const state = useBinarySource(apiUrl(page.preview_url), "image/webp");
  const url = state.kind === "ready" ? state.objectUrl : null;
  return <figure className="my-3 rounded-lg border border-[var(--border)] p-2">
    <figcaption className="mb-2 break-words text-xs text-[var(--muted-foreground)]">{page.title}</figcaption>
    {url ? <button
      type="button"
      onClick={(event) => gallery?.openImage(page.preview_url, event.currentTarget)}
      aria-label={`${t("View full-size image")}: ${page.title}`}
      aria-haspopup="dialog"
      data-chat-image-key={page.preview_url}
      data-chat-image-group={gallery?.groupKey ?? ""}
      data-chat-image-name={page.title}
      className="block h-96 w-full cursor-zoom-in rounded-md focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)] [&_img]:cursor-zoom-in"
    >
      <ImagePreview url={url} filename={page.title} />
    </button>
      : <p role="status" className="text-sm">{state.kind === "error" ? t("Failed to load image.") : t("Loading...")}</p>}
  </figure>;
}

/** Render publication receipts; publication does not prove that a learner viewed a page. */
export function MasterySourcePresentation({ events, placed }: {
  events: StreamEvent[];
  /** Preview URLs already rendered where their tool call happened. */
  placed?: ReadonlySet<string>;
}) {
  return <ChatImageGalleryProvider>
    {presentedPages(events, placed ?? NONE).map(page => <SourcePage key={page.preview_url} page={page} />)}
  </ChatImageGalleryProvider>;
}

const NONE: ReadonlySet<string> = new Set();

/** The pages one tool call presented, shown where that call happened. */
export function MasterySourcePages({ pages }: { pages: PresentedPage[] }) {
  return <ChatImageGalleryProvider>
    {pages.map(page => <SourcePage key={page.preview_url} page={page} />)}
  </ChatImageGalleryProvider>;
}
