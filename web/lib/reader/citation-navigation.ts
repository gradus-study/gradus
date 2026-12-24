// MIT-licensed project file (not derived from DeepTutor sources).

import { readerPageRoute } from "@/lib/learning-routes";

import type { ReaderTabTarget } from "./sidebar-url";

/** Where a citation's reader can appear. */
export interface ReaderOpenDestination {
  /** True on a phone, where a 440px side column covers the conversation. */
  narrow: boolean;
  /** Opens the reader tab beside the conversation; false when it could not. */
  openBesideConversation: () => boolean;
  /** Goes to the reader's own page, as the phone layout expects. */
  navigate: (href: string) => void;
}

/**
 * Chooses between the side reader and the full-screen route.
 *
 * The decision lives here rather than in the chat shell so it can be
 * exercised without mounting the whole conversation surface, and so both
 * citation markers and the reference list agree on it.
 */
export class CitationNavigation {
  /** `(max-width: 767px)` is the app shell's own phone breakpoint. */
  static readonly NARROW_QUERY = "(max-width: 767px)";

  static isNarrowViewport(): boolean {
    return (
      typeof window !== "undefined" &&
      window.matchMedia(CitationNavigation.NARROW_QUERY).matches
    );
  }

  /** The full-screen reader route for a book and the page a citation names. */
  static readerRoute(target: ReaderTabTarget): string {
    return readerPageRoute(
      target.bookId,
      target.citedPageId || target.pageId,
      { source: target.source },
    );
  }

  static openReader(
    target: ReaderTabTarget,
    destination: ReaderOpenDestination,
  ): boolean {
    if (destination.narrow) {
      destination.navigate(CitationNavigation.readerRoute(target));
      return true;
    }
    // False keeps the citation marker's own destination, so a click that
    // could not open a tab still reaches the full reader route.
    return destination.openBesideConversation();
  }
}
