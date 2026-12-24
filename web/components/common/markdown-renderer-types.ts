// Modified by the Gradus project, 2026.

/** A citation marker's own destination, when the turn's sources name one. */
export interface CitationLinkTarget {
  href: string;
  /** External links open in a new tab and keep the browser's own click. */
  external?: boolean;
  /** The reader page a book target opens at, for the control's accessible name. */
  page?: string;
}

export interface MarkdownRendererProps {
  content: string;
  /** Opt-in learning content boundary, with its existing unscaled pixel size. */
  learningTextSize?: number;
  className?: string;
  variant?: "default" | "compact" | "prose" | "trace";
  enableMath?: boolean;
  enableCode?: boolean;
  enableMermaid?: boolean;
  enableImages?: boolean;
  allowHtml?: boolean;
  /** Add source-line markers used by synchronized editor previews. */
  trackSourceLines?: boolean;
  /**
   * Return true when the citation was handled elsewhere (the side reader
   * opened). False keeps the reference-list anchor behaviour.
   */
  onCitationClick?: (ids: string[], locator: string) => boolean;
  /**
   * The marker's own destination: the full reader route for a book page, or
   * the source URL for a web result. Null keeps the reference-list anchor.
   */
  citationLinkFor?: (id: string) => CitationLinkTarget | null;
  /**
   * A key derived from the rows the resolver reads, not from the callback's
   * identity: it changes when a `sources` event lands, and only then. The
   * renderers rebuild their markdown component map on it so a marker painted
   * before its sources arrived picks up its own href. The callbacks above are
   * read through refs, so a new callback identity alone does not force that.
   */
  citationVersion?: string | number;
  /**
   * Emit `data-md-math="pending"|"ready"` on the root so an off-screen export
   * stage can wait for the async KaTeX pass. Off by default: the marker flips
   * when the plugin lands, which would otherwise leak into DOM comparisons.
   */
  readinessMarkers?: boolean;
}
