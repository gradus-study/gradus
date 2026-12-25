// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The one anchor scheme every rendered Markdown heading shares.
 *
 * The chat renderers assign heading ids and the LaTeX post-processor writes
 * the table-of-contents links that point at them, so both sides have to agree
 * on the same string for the same heading. Keeping the rule in one class is
 * what keeps a link from scrolling to the wrong place (or nowhere).
 *
 * Scheme, stable across releases:
 *
 * - Headings with ASCII word characters use the historical slug: lowercase,
 *   everything except word characters, whitespace and `-` dropped, whitespace
 *   runs collapsed to `-`. Mixed headings such as `第1章 Overview` therefore
 *   keep the anchor `1-overview` they have always had.
 * - A heading with no ASCII word characters left (most Chinese headings) is
 *   percent-encoded losslessly instead. Distinct CJK headings stay distinct,
 *   and decoding the fragment gives back the words the learner sees.
 *
 * An empty result means the heading has no text at all; callers should then
 * leave the id off rather than emit an empty one.
 */
export class MarkdownHeadingAnchor {
  /** Citation chips always point at the reference section's fixed id. */
  static readonly REFERENCE_ID = "references";

  private static readonly REFERENCE_HEADING =
    /^(?:references|参考文献|参考资料|参考与引用)$/i;

  /** The anchor for a heading's rendered text. */
  static forHeading(text: string): string {
    const trimmed = String(text ?? "").trim();
    if (MarkdownHeadingAnchor.REFERENCE_HEADING.test(trimmed)) {
      return MarkdownHeadingAnchor.REFERENCE_ID;
    }
    return MarkdownHeadingAnchor.forText(trimmed);
  }

  static forText(text: string): string {
    const trimmed = String(text ?? "").trim();
    if (!trimmed) return "";
    const ascii = trimmed
      .toLowerCase()
      .replace(/[^\w\s-]/g, "")
      .replace(/\s+/g, "-");
    return ascii || encodeURIComponent(trimmed);
  }
}
