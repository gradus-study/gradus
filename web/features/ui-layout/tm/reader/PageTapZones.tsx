// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import type { MouseEvent, ReactNode } from "react";

export type PageTapDirection = "previous" | "next" | "center";

const INTERACTIVE_SELECTOR = [
  "a",
  "button",
  "input",
  "textarea",
  "select",
  "option",
  "audio",
  "video",
  "label",
  "summary",
  "details",
  "[contenteditable='true']",
  "[role='link']",
  "[role='button']",
  "[role='checkbox']",
  "[role='radio']",
  "[role='slider']",
  "[role='switch']",
  "[role='tab']",
  "[role='textbox']",
  "[role='menuitem']",
  "[role='menuitemradio']",
  "[data-reader-no-tap]",
].join(",");

export interface PageTapZoneInput {
  target: EventTarget | null;
  clientX: number;
  rect: { left: number; width: number };
  hasSelection: boolean;
}

/**
 * Maps a click in the reading area to a page turn.
 *
 * The outer quarters turn pages, the middle half toggles the reader header,
 * and clicks on interactive controls or an active text selection are left
 * alone. Kept as a class so the geometry and the ignore rules can be tested
 * without a browser.
 */
export class PageTapZoneResolver {
  static resolve(input: PageTapZoneInput): PageTapDirection | null {
    if (input.hasSelection) return null;
    const target = input.target;
    if (target && typeof (target as Element).closest === "function") {
      if ((target as Element).closest(INTERACTIVE_SELECTOR)) return null;
    }
    if (!(input.rect.width > 0)) return null;
    const ratio = (input.clientX - input.rect.left) / input.rect.width;
    if (ratio < 0.25) return "previous";
    if (ratio > 0.75) return "next";
    return "center";
  }
}

export interface PageTapZonesProps {
  /** Page turns are a paged-mode shortcut; the centre tap works in both layouts. */
  enabled: boolean;
  onPrevious: () => void;
  onNext: () => void;
  onCenter?: () => void;
  className?: string;
  children: ReactNode;
}

/**
 * The paged-mode click surface. Header buttons remain the keyboard and
 * screen-reader way to turn pages; these zones are a pointer shortcut.
 */
export function PageTapZones({
  enabled,
  onPrevious,
  onNext,
  onCenter,
  className,
  children,
}: PageTapZonesProps) {
  const handleClick = (event: MouseEvent<HTMLDivElement>) => {
    // The second click of a double-click is a text selection, not a page turn.
    if (event.defaultPrevented || event.button !== 0 || event.detail > 1) return;
    const selection =
      typeof window === "undefined" ? "" : (window.getSelection()?.toString() ?? "");
    const direction = PageTapZoneResolver.resolve({
      target: event.target,
      clientX: event.clientX,
      rect: event.currentTarget.getBoundingClientRect(),
      hasSelection: selection.trim().length > 0,
    });
    if (direction === "center") onCenter?.();
    else if (!enabled) return;
    else if (direction === "previous") onPrevious();
    else if (direction === "next") onNext();
  };

  return (
    <div data-reader-tap-zones="" onClick={handleClick} className={className}>
      {children}
    </div>
  );
}
