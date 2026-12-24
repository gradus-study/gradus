// MIT-licensed project file (not derived from DeepTutor sources).

import type { ReaderViewMode } from "@/lib/reader";

/**
 * The reader header's optional actions, strongest first.
 *
 * The pager and the zoom group always stay on the row. These actions have a
 * permanent home on the desktop row — contents on the left, the rest on the
 * right — while the phone header moves the ones that do not fit into its menu.
 * "citation" is the strongest because it returns the learner to the page a
 * citation opened; the save/book actions are the weakest.
 */
export type ReaderHeaderAction =
  | "citation"
  | "mode"
  | "toc"
  | "fit"
  | "layout"
  | "open"
  | "library";

export interface ReaderHeaderFitOptions {
  mode: ReaderViewMode;
  hasCitation: boolean;
  hasOpen: boolean;
  hasLibrary: boolean;
  /** A file as it is: one view, no contents, and pages only if it has several. */
  file?: { hasPages: boolean };
}

/**
 * Decides how many optional header actions fit on the phone header.
 *
 * The input is the header's own width, never the viewport: the side panel and
 * the full-screen route are different containers at the same window size. The
 * reserved widths mirror the rendered controls (32px icon buttons, 20px page
 * label, 40px zoom value, 8px inline padding); the title keeps a readable
 * minimum before an action may appear. Desktop rows do not call this; they
 * keep every action and let the title truncate instead.
 */
export class ReaderHeaderFit {
  static readonly ACTION_ORDER: readonly ReaderHeaderAction[] = [
    "citation",
    "mode",
    "toc",
    "fit",
    "layout",
    "open",
    "library",
  ];

  /** The narrowest title worth keeping; below this, actions go to the menu. */
  static readonly TITLE_MIN_WIDTH = 88;

  /**
   * Width at which the three zones can share the row as equal side columns.
   *
   * The right zone needs room for five 24px actions, the centre for the
   * pager, and both side columns for the 48px left controls. Below this the
   * equal columns would be narrower than their contents, so the same three
   * zones become a tight flex row: the title takes the remainder and the
   * fixed groups keep their width.
   */
  static readonly ROOMY_MIN_WIDTH = 520;

  /**
   * Width below which the zoom/text-size group leaves the row.
   *
   * That group is the first thing to go when the title would otherwise have
   * almost no room; the page field and every action stay, and the text-size
   * steps move into the header's overflow menu. In the narrow side panel the
   * zoom gestures and the reader's settings remain available, and the
   * full-screen reader always has room for the group.
   */
  static readonly ZOOM_MIN_WIDTH = 560;

  private static readonly ICON_STEP = 36; // 32px button + 4px gap
  /** Everything on the row except the title's own minimum width. */
  private static readonly ROW_CHROME_WIDTH =
    32 + // back / close
    104 + // previous + page label + next
    104 + // zoom out + value + zoom in
    32 + // overflow trigger
    16 + // inline padding
    20; // gaps between the fixed groups
  private static readonly CHROME_WIDTH =
    ReaderHeaderFit.ROW_CHROME_WIDTH + ReaderHeaderFit.TITLE_MIN_WIDTH;

  /** Every action this reader instance can offer, strongest first. */
  static available(options: ReaderHeaderFitOptions): ReaderHeaderAction[] {
    return ReaderHeaderFit.ACTION_ORDER.filter((action) => {
      if (action === "citation") return options.hasCitation;
      if (action === "fit") return options.mode === "original";
      if (action === "open") return options.hasOpen;
      if (action === "library") return options.hasLibrary;
      if (action === "mode" || action === "toc") return !options.file;
      if (action === "layout") return !options.file || options.file.hasPages;
      return true;
    });
  }

  /** The actions that fit directly on the row at this container width. */
  static visible(width: number, options: ReaderHeaderFitOptions): ReaderHeaderAction[] {
    const budget = width - ReaderHeaderFit.CHROME_WIDTH;
    if (budget < ReaderHeaderFit.ICON_STEP) return [];
    const count = Math.floor(budget / ReaderHeaderFit.ICON_STEP);
    return ReaderHeaderFit.available(options).slice(0, count);
  }

  /** Whether the three zones can keep their equal, centred side columns. */
  static centeredRow(width: number): boolean {
    return width >= ReaderHeaderFit.ROOMY_MIN_WIDTH;
  }

  /** Whether the zoom or text-size group stays on the row at this width. */
  static showsZoom(width: number): boolean {
    return width >= ReaderHeaderFit.ZOOM_MIN_WIDTH;
  }
}
