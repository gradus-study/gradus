// Modified by the Gradus project, 2026.
/**
 * DOM-side citation-anchor resolution shared by RichMarkdownRenderer and
 * SimpleMarkdownRenderer. Deliberately kept out of markdown-display.ts,
 * which is pure string logic exercised by node tests — this helper touches
 * `document`.
 *
 */

import {
  citationAnchorIdFor,
  safeDecodeURIComponent,
} from "@/core/answer/markdown-display";

const EMPHASIS_CLASS = "citation-entry-emphasis";
const EMPHASIS_MS = 2000;

/**
 * Resolve the element a citation link should scroll to and flash it briefly
 * when the marker names a numbered reference entry.
 */
export class CitationAnchor {
  /**
   * Fallback chain: the citation id's own anchor, then the link's `#hash`
   * chunk anchor, then the reference entry with the same number, then the
   * `references` section. Returns the target, or null when nothing matched;
   * the caller performs its own scroll.
   */
  static find(href: string | undefined, id?: string): HTMLElement | null {
    const exact = id ? citationAnchorIdFor(id) : null;
    const hash = href?.startsWith("#") ? safeDecodeURIComponent(href.slice(1)) : "";
    // A merged reference entry keeps one `#ref-cit-…` anchor per cited chunk,
    // and the marker's href names the chunk that matched. Landing on the entry
    // instead would scroll past the line the answer quoted.
    const anchorId = exact || hash;
    const anchor =
      anchorId && anchorId !== "references"
        ? document.getElementById(anchorId)
        : null;
    const entry = this.referenceEntry(id);
    const target =
      anchor ??
      entry ??
      document.getElementById(hash || "") ??
      document.getElementById("references");
    this.reveal(target);
    if (entry && target) this.emphasise(target);
    return target;
  }

  /** Opens an enclosing `<details>` so a hidden target is actually visible. */
  private static reveal(target: HTMLElement | null): void {
    const parentDetails = target?.closest("details");
    if (parentDetails instanceof HTMLDetailsElement) {
      parentDetails.open = true;
    }
  }

  /**
   * The reference-list entry numbered like the citation marker, or null.
   *
 * Entries are written as `[1] <source>`, either as list items, paragraphs
 * or table rows. A heading only names its section, so the entries are the
 * siblings after it up to the next heading; a `<details>` wrapper is searched
 * inside. The first block in document order that starts with the marker
 * wins, descending into any match nested inside it, so a section wrapper
 * that happens to begin with the same text never becomes the highlight.
 * When two blocks carry exactly that text (a table is wrapped in a `div`),
 * the inner one wins.
   */
  private static referenceEntry(id?: string): HTMLElement | null {
    const number = this.markerNumber(id);
    if (!number) return null;
    const section = document.getElementById("references");
    if (!section) return null;
    // `[1]` must not match `[10]`/`[11]`: only a non-digit may follow the
    // closing bracket.
    const marker = new RegExp(`^\\[${number}\\](?!\\d)`);
    const candidates = this.entryRoots(section).flatMap((root) => {
      const blocks = Array.from(
        root.querySelectorAll<HTMLElement>("li, p, tr, dd, div"),
      );
      if (root.matches("li, p, tr, dd, div")) blocks.unshift(root as HTMLElement);
      return blocks;
    }).filter((element) =>
      marker.test((element.textContent || "").replace(/\s+/g, " ").trim()),
    );
    if (!candidates.length) return null;
    // Candidates arrive in document order, so the first match is the one to
    // keep; a match nested inside it is the actual entry (a `div` or section
    // wrapper can begin with the same text).
    return candidates.reduce((chosen, candidate) =>
      chosen.contains(candidate) ? candidate : chosen,
    );
  }

  /**
   * The elements whose text can be a reference entry.
   *
   * A rendered "References" heading only marks where the list begins; the
   * entries are its siblings, until the next heading starts another section.
   * A `<details id="references">` wrapper holds its entries inside instead.
   */
  private static entryRoots(section: HTMLElement): Element[] {
    if (!/^H[1-6]$/.test(section.tagName)) return [section];
    const roots: Element[] = [];
    let node = section.nextElementSibling;
    while (node) {
      if (/^H[1-6]$/.test(node.tagName)) break;
      roots.push(node);
      node = node.nextElementSibling;
    }
    return roots;
  }

  /**
   * The reference entry a marker names, or null when it names none.
   *
   * `3`, `rag-3`, `web-3`, `src-3` and `code-3` all name entry 3 — the same
   * set the display layer accepts as a prefixed marker
   * (`web/core/answer/markdown-display.ts`). No backend tool emits a prefix;
   * `code-` survives only because the renderer still accepts it.
   *
   * Research markers (`CIT-1-01`, `PLAN-01`, `web/core/answer/markdown-display.ts`)
   * are not entry numbers: the report writes its own `<details
   * id="references">` list and links each marker straight at its `ref-cit-…`
   * anchor (`deeptutor/agents/research/pipeline.py:1422-1458`,
   * `_citation_markdown_link` at 2627-2628), so they resolve through their
   * anchor and never through a `[N]` entry.
   */
  private static markerNumber(id?: string): string | null {
    const value = String(id || "").trim();
    const prefixed = /^(?:web|rag|code|src)-(\d+)$/i.exec(value);
    if (prefixed) return prefixed[1];
    return /^\d+$/.test(value) ? value : null;
  }

  /** Adds the emphasis class and drops it again after a short beat. */
  private static emphasise(target: HTMLElement): void {
    target.classList.remove(EMPHASIS_CLASS);
    // Restart the animation when the same entry is clicked twice.
    void target.offsetWidth;
    target.classList.add(EMPHASIS_CLASS);
    const previous = Number(target.dataset.citationEmphasisTimer || 0);
    if (previous) window.clearTimeout(previous);
    const timer = window.setTimeout(() => {
      target.classList.remove(EMPHASIS_CLASS);
      delete target.dataset.citationEmphasisTimer;
    }, EMPHASIS_MS);
    target.dataset.citationEmphasisTimer = String(timer);
  }
}
