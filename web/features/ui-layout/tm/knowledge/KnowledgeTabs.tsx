// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { LibraryTab } from "./catalog-model";
import { useLibraryTabs } from "./useLibraryTabs";

/** Share of the visible width one arrow click scrolls. */
const ARROW_SCROLL_SHARE = 0.8;
/** Room kept beside a tab scrolled into view, so the edge fade never dims it. */
const EDGE_CLEARANCE = 24;

export function tabElementId(prefix: string, tab: LibraryTab): string {
  return `${prefix}-tab-${tab.slug}`;
}

export function panelElementId(prefix: string, tab: LibraryTab | null): string {
  return `${prefix}-panel-${tab?.slug ?? "all"}`;
}

/**
 * The library tabs. The status dot is decoration for sighted users; the same
 * fact is part of the tab's accessible name, because colour alone never
 * carries the state. The maintenance menu sits outside this tablist.
 *
 * When the libraries do not fit, the row scrolls sideways: the cut edge fades
 * and an arrow appears in its own gutter on that side, outside the scrolling
 * viewport, so it never covers a tab. The arrows are a pointer
 * affordance only; keyboard users move with the tablist's own arrow keys, and
 * the selected tab is always scrolled into view.
 */
export function KnowledgeTabs({
  tabs,
  activeId,
  onSelect,
  idPrefix,
}: {
  tabs: readonly LibraryTab[];
  activeId: string | null;
  onSelect: (id: string | null) => void;
  idPrefix: string;
}) {
  const { t } = useTranslation();
  const { setTabRef, tabIndex, onKeyDown } = useLibraryTabs(
    tabs,
    activeId,
    onSelect,
  );
  const { listRef, overflow, measure, scrollByPage } = useTabOverflow(
    tabs,
    activeId,
  );

  return (
    <div
      className="kn-tabs-scroller"
      data-overflow-start={overflow.start || undefined}
      data-overflow-end={overflow.end || undefined}
    >
      {overflow.start ? (
        <ScrollArrow side="start" onClick={() => scrollByPage(-1)} />
      ) : null}
      <div
        ref={listRef}
        className="kn-tablist"
        role="tablist"
        aria-label={t("Knowledge bases")}
        onKeyDown={onKeyDown}
        onScroll={measure}
      >
        {tabs.map((tab) => {
          const name = tab.name ?? t("All libraries");
          const status = statusText(tab, t);
          const label = [name]
            .concat(tab.unavailable ? [] : t("{{count}} books", { count: tab.count }))
            .concat(status)
            .filter(Boolean)
            .join(", ");
          return (
            <button
              key={tab.id ?? "all"}
              ref={setTabRef(tab)}
              id={tabElementId(idPrefix, tab)}
              type="button"
              role="tab"
              aria-selected={tab.id === activeId}
              aria-controls={panelElementId(idPrefix, tab)}
              aria-label={label}
              tabIndex={tabIndex(tab)}
              className="kn-tab"
              data-status={tab.status}
              data-unavailable={tab.unavailable || undefined}
              onClick={() => onSelect(tab.id)}
            >
              <span className="kn-tab-name">{name}</span>
              {!tab.unavailable ? (
                <span className="kn-tab-count">{tab.count}</span>
              ) : null}
              {tab.unavailable ? (
                <span className="kn-tab-state">{t("Unavailable")}</span>
              ) : tab.status !== "none" ? (
                <span className="kn-tab-dot" aria-hidden />
              ) : null}
            </button>
          );
        })}
      </div>
      {overflow.end ? (
        <ScrollArrow side="end" onClick={() => scrollByPage(1)} />
      ) : null}
    </div>
  );
}

/** A pointer-only scroll control; it is not a tab stop and not announced. */
function ScrollArrow({
  side,
  onClick,
}: {
  side: "start" | "end";
  onClick: () => void;
}) {
  const Icon = side === "start" ? ChevronLeft : ChevronRight;
  return (
    <button
      type="button"
      className={`kn-tabs-arrow kn-tabs-arrow-${side}`}
      aria-hidden
      tabIndex={-1}
      data-testid={`kn-tabs-arrow-${side}`}
      onClick={onClick}
    >
      <Icon size={16} strokeWidth={1.8} />
    </button>
  );
}

/**
 * Which edges of the tab row hide tabs. Measured on scroll, on resize and
 * whenever the tab set or the selection changes; the selected tab is
 * scrolled into view so a deep link to the eighth library shows its tab.
 */
function useTabOverflow(tabs: readonly LibraryTab[], activeId: string | null) {
  const listRef = useRef<HTMLDivElement>(null);
  const [overflow, setOverflow] = useState({ start: false, end: false });

  const measure = useCallback(() => {
    const list = listRef.current;
    if (!list) return;
    const start = list.scrollLeft > 1;
    const end = list.scrollLeft + list.clientWidth < list.scrollWidth - 1;
    setOverflow((previous) =>
      previous.start === start && previous.end === end
        ? previous
        : { start, end },
    );
  }, []);

  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const observer = new ResizeObserver(() => measure());
    observer.observe(list);
    return () => observer.disconnect();
  }, [measure]);

  // Only the row scrolls here, never the page: a catalogue poll must not
  // pull a reader who scrolled down the list back up to the tabs. The tab
  // count, not the array, is the dependency, so a poll that rebuilds the
  // same tabs leaves a row the user scrolled by hand where it is.
  const tabCount = tabs.length;
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const list = listRef.current;
      const tab = list?.querySelector<HTMLElement>(
        '[role="tab"][aria-selected="true"]',
      );
      if (list && tab) {
        const row = list.getBoundingClientRect();
        const box = tab.getBoundingClientRect();
        if (box.left < row.left) {
          list.scrollLeft -= row.left - box.left + EDGE_CLEARANCE;
        } else if (box.right > row.right) {
          list.scrollLeft += box.right - row.right + EDGE_CLEARANCE;
        }
      }
      measure();
    });
    return () => cancelAnimationFrame(frame);
  }, [tabCount, activeId, measure]);

  const scrollByPage = useCallback((direction: 1 | -1) => {
    const list = listRef.current;
    if (!list) return;
    const left = direction * list.clientWidth * ARROW_SCROLL_SHARE;
    if (typeof list.scrollBy === "function") {
      list.scrollBy({ left, behavior: "smooth" });
    } else {
      list.scrollLeft += left;
    }
  }, []);

  return { listRef, overflow, measure, scrollByPage };
}

function statusText(
  tab: LibraryTab,
  t: (key: string, options?: Record<string, unknown>) => string,
): string {
  if (tab.unavailable) return t("Unavailable");
  const ocr = tab.library?.ocr;
  if (!ocr) return "";
  if (ocr.failed > 0) {
    return `${t("Recognition failed")} ${ocr.failed}`;
  }
  const recognising = ocr.running + ocr.queued;
  if (recognising > 0) return `${t("Recognising")} ${recognising}`;
  if (ocr.partial > 0) {
    return `${t("Some pages not recognised")} ${ocr.partial}`;
  }
  return "";
}
