// MIT-licensed project file (not derived from DeepTutor sources).

import { pageAccount } from "../account/recovery-principal";
import { browserStorage } from "../storage";

/** Whose choices these are on this page; null without accounts. */
export function readerUserId(): string | null {
  const account = pageAccount();
  return account?.startsWith("user:") ? account.slice("user:".length) : null;
}

/** Reflowed HTML is the default; the reader may choose the original. */
export type ReaderViewMode = "reflow" | "original";

/** How the whole book is presented: one continuous column or one page at a time. */
export type ReaderLayoutMode = "scroll" | "paged";

export interface ReaderModeStore {
  load(userId: string | null, bookId: string): ReaderViewMode;
  save(userId: string | null, bookId: string, mode: ReaderViewMode): void;
}

export interface ReaderLayoutStore {
  load(userId: string | null, bookId: string): ReaderLayoutMode;
  save(userId: string | null, bookId: string, mode: ReaderLayoutMode): void;
}

export interface ReaderPositionStore {
  load(userId: string | null, bookId: string): string | null;
  save(userId: string | null, bookId: string, pageId: string): void;
}

/** Reflowed-text sizes the reader offers, in percent of its base size. */
export const READER_FONT_SIZES = [85, 100, 115, 130, 150, 175] as const;

export type ReaderFontSize = (typeof READER_FONT_SIZES)[number];

export interface ReaderFontSizeStore {
  load(userId: string | null): ReaderFontSize;
  save(userId: string | null, size: ReaderFontSize): void;
}

function scopedKey(prefix: string, userId: string | null, bookId: string): string {
  return `${prefix}.${userId?.trim() || "anonymous"}.${bookId}`;
}

/**
 * Browser-local implementation until the backend preference endpoint exists.
 *
 * The key includes both the account and the book, so one learner's choice does
 * not leak into another account or another book on the same device. Every
 * storage call is guarded: private modes and quota failures must leave the
 * default (reflow) intact rather than break the reader.
 */
export class LocalReaderModeStore implements ReaderModeStore {
  private static readonly PREFIX = "gradus.reader.mode";

  private key(userId: string | null, bookId: string): string {
    return scopedKey(LocalReaderModeStore.PREFIX, userId, bookId);
  }

  load(userId: string | null, bookId: string): ReaderViewMode {
    try {
      return browserStorage.readRaw("local", this.key(userId, bookId)) === "original"
        ? "original"
        : "reflow";
    } catch {
      return "reflow";
    }
  }

  save(userId: string | null, bookId: string, mode: ReaderViewMode): void {
    try {
      browserStorage.writeRaw("local", this.key(userId, bookId), mode);
    } catch {
      // The current page already reflects the choice; persistence is optional.
    }
  }
}

/**
 * Remembers the reading layout per account and book, with scrolling as the
 * default. Storage failures fall back to that default instead of breaking the
 * reader; the same per-user, per-book keying keeps choices from leaking.
 */
export class LocalReaderLayoutStore implements ReaderLayoutStore {
  private static readonly PREFIX = "gradus.reader.layout";

  load(userId: string | null, bookId: string): ReaderLayoutMode {
    try {
      return browserStorage.readRaw("local", scopedKey(LocalReaderLayoutStore.PREFIX, userId, bookId)) ===
        "paged"
        ? "paged"
        : "scroll";
    } catch {
      return "scroll";
    }
  }

  save(userId: string | null, bookId: string, mode: ReaderLayoutMode): void {
    try {
      browserStorage.writeRaw("local", scopedKey(LocalReaderLayoutStore.PREFIX, userId, bookId), mode);
    } catch {
      // The current layout already reflects the choice; persistence is optional.
    }
  }
}

/**
 * Remembers the page a learner last reached in a book, per account and book.
 *
 * The catalogue's "Read" entry opens the full-screen reader without a page
 * parameter; the route asks this store where the learner stopped. A missing or
 * unreadable entry means "no record", so the reader starts at the first page
 * exactly as it does for a plain book link.
 */
export class LocalReaderPositionStore implements ReaderPositionStore {
  private static readonly PREFIX = "gradus.reader.position";

  load(userId: string | null, bookId: string): string | null {
    try {
      const pageId = browserStorage
        .readRaw("local", scopedKey(LocalReaderPositionStore.PREFIX, userId, bookId))
        ?.trim();
      return pageId ? pageId : null;
    } catch {
      return null;
    }
  }

  save(userId: string | null, bookId: string, pageId: string): void {
    const page = pageId.trim();
    if (!page) return;
    try {
      browserStorage.writeRaw(
        "local",
        scopedKey(LocalReaderPositionStore.PREFIX, userId, bookId),
        page,
      );
    } catch {
      // The current page already reflects the position; persistence is optional.
    }
  }
}

/**
 * Remembers the reflowed-text size per account, not per book: a learner who
 * needs larger type wants it in every book. This is the reader's own setting
 * and never touches the site-wide content font scale. Unknown or unwritable
 * values fall back to 100%, exactly like a first visit.
 */
export class LocalReaderFontSizeStore implements ReaderFontSizeStore {
  private static readonly PREFIX = "gradus.reader.fontSize";
  private static readonly DEFAULT: ReaderFontSize = 100;

  private key(userId: string | null): string {
    return `${LocalReaderFontSizeStore.PREFIX}.${userId?.trim() || "anonymous"}`;
  }

  load(userId: string | null): ReaderFontSize {
    try {
      const parsed = Number(browserStorage.readRaw("local", this.key(userId)));
      return (READER_FONT_SIZES as readonly number[]).includes(parsed)
        ? (parsed as ReaderFontSize)
        : LocalReaderFontSizeStore.DEFAULT;
    } catch {
      return LocalReaderFontSizeStore.DEFAULT;
    }
  }

  save(userId: string | null, size: ReaderFontSize): void {
    try {
      browserStorage.writeRaw("local", this.key(userId), String(size));
    } catch {
      // The current page already reflects the choice; persistence is optional.
    }
  }
}
