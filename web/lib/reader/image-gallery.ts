// MIT-licensed project file (not derived from DeepTutor sources).

import type { ReaderPage, ReaderPageRef } from "@/core/reading/types";

/** One image the reader can open in its lightbox, in book order. */
export interface ReaderGalleryImage {
  /** Stable within one rendered book; identifies the trigger and the slide. */
  key: string;
  src: string;
  alt: string;
  pageId: string;
}

export interface ReaderGalleryPage {
  /** The loaded page, or null while it has not arrived. */
  page: ReaderPage | null;
  /** True when this page is presented as its original page image. */
  pageImage: boolean;
}

/**
 * The images in the pages loaded so far, in reading order.
 *
 * A page contributes exactly one kind of image: its original page scan while
 * the reader shows the original (or is falling back to it), otherwise the
 * inline figures in its reflowed blocks. Keys are built the same way when the
 * page is rendered, so a click can name the picture it opened.
 */
export class ReaderImageGallery {
  private static readonly IMAGE_TAG =
    /<img\b([^>]*)>/gi;

  private static readonly SRC_ATTRIBUTE =
    /\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/i;

  private static readonly ALT_ATTRIBUTE =
    /\balt\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))/i;

  static pageImageKey(pageId: string): string {
    return `${pageId}:page-image`;
  }

  static blockImageKey(pageId: string, ordinal: number): string {
    return `${pageId}:image:${ordinal}`;
  }

  /** Inline figures in trusted reflowed HTML, in document order. */
  static imagesInHtml(pageId: string, html: string): Array<{ key: string; src: string; alt: string }> {
    const images: Array<{ key: string; src: string; alt: string }> = [];
    for (const match of html.matchAll(ReaderImageGallery.IMAGE_TAG)) {
      const attributes = match[1] ?? "";
      const src = ReaderImageGallery.attribute(attributes, ReaderImageGallery.SRC_ATTRIBUTE);
      if (!src) continue;
      images.push({
        key: ReaderImageGallery.blockImageKey(pageId, images.length),
        src,
        alt: ReaderImageGallery.attribute(attributes, ReaderImageGallery.ALT_ATTRIBUTE),
      });
    }
    return images;
  }

  static collect(
    pages: ReaderPageRef[],
    resolve: (pageId: string) => ReaderGalleryPage,
  ): ReaderGalleryImage[] {
    const gallery: ReaderGalleryImage[] = [];
    for (const pageRef of pages) {
      const { page, pageImage } = resolve(pageRef.id);
      if (!page) continue;
      if (pageImage) {
        if (!page.imageUrl) continue;
        gallery.push({
          key: ReaderImageGallery.pageImageKey(page.id),
          src: page.imageUrl,
          alt: page.title || pageRef.title,
          pageId: page.id,
        });
        continue;
      }
      for (const block of page.blocks) {
        for (const image of ReaderImageGallery.imagesInHtml(page.id, block.html)) {
          gallery.push({ ...image, pageId: page.id });
        }
      }
    }
    return gallery;
  }

  private static attribute(attributes: string, pattern: RegExp): string {
    const match = attributes.match(pattern);
    const entities: Record<string, string> = {
      "&amp;": "&", "&quot;": '\"', "&#x27;": "'", "&lt;": "<", "&gt;": ">",
    };
    // The server escapes attributes once; decode once without reparsing markup.
    return (match?.[1] ?? match?.[2] ?? match?.[3] ?? "")
      .replace(/&(?:amp|quot|#x27|lt|gt);/g, (entity) => entities[entity])
      .trim();
  }
}
