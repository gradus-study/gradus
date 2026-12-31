"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, Search, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { cn } from "@/shared/ui/styles";

/** A book as the picker shows it. `edition` is a number as text ("4") or empty. */
export interface PickerBook {
  kb_id?: string;
  kb_name: string;
  document_id: string;
  /** Display/search metadata only; never used to select or exclude a book. */
  path?: string;
  title: string;
  edition: string;
  authors?: string[];
  authors_et_al?: boolean;
  /** Pages of the book file when its record says; used to bound page ranges where the book is bound. */
  page_count?: number | null;
  /** Short state label when the row has no stable `document_id` yet and cannot be selected. */
  status?: string;
}

/** Format at most two authors, appending "et al." when truncated or `etAl` is set. */
export function formatAuthors(
  authors: string[] | undefined,
  etAl: boolean | undefined,
  t: (key: string) => string,
): string {
  const names = (authors ?? []).map((name) => name.trim()).filter(Boolean);
  if (!names.length) return "";
  const joined = names.slice(0, 2).join(t("authorSeparator"));
  return names.length > 2 || etAl ? `${joined} ${t("et al.")}` : joined;
}

const KB_PREFIXES = ["admin:kb:", "user:kb:", "account:kb:"];

export const hasKbPrefix = (value: string) =>
  KB_PREFIXES.some((prefix) => value.startsWith(prefix));

export const stripKbPrefix = (value: string) => {
  for (const prefix of KB_PREFIXES) {
    if (value.startsWith(prefix)) return value.slice(prefix.length);
  }
  return value;
};

export const bookKey = (b: Pick<PickerBook, "kb_id" | "kb_name" | "document_id">) =>
  `${b.kb_id || b.kb_name}\u0000${b.document_id}`;

const bookLibraryKey = (b: Pick<PickerBook, "kb_id" | "kb_name">) => b.kb_id || b.kb_name;

const isBookDisabled = (b: Pick<PickerBook, "document_id">) => !b.document_id;

const isBookExcluded = (
  b: Pick<PickerBook, "kb_id" | "kb_name" | "document_id">,
  excludedSet: Set<string>,
) => {
  if (!b.document_id) return false;
  if (excludedSet.has(bookKey(b))) return true;
  // Admin / single-user drafts and legacy attached sources may carry an unprefixed kb_id,
  // while /api/kb-catalog/books always returns a prefixed kb_id (e.g. "admin:kb:<name>").
  if (b.kb_id && hasKbPrefix(b.kb_id)) {
    return excludedSet.has(`${stripKbPrefix(b.kb_id)}\u0000${b.document_id}`);
  }
  return false;
};

const ALL = "\u0000all";

/**
 * Search-first book picker: a search field that takes focus, knowledge-base chips when there are
 * two or more knowledge bases, and the matching books. Shown inline where the choice is made; it holds no data
 * of its own, so any page (question sources, the chat book selector) can pass its books in.
 */
export function BookPicker({
  books,
  label,
  loading = false,
  error = "",
  exclude = [],
  excludeDocumentIds = [],
  onPick,
  onClose,
}: {
  books: PickerBook[];
  /** Accessible name of the picker, e.g. "Choose a book". */
  label: string;
  loading?: boolean;
  error?: string;
  /** Books not to offer (for example the one already chosen elsewhere). */
  exclude?: string[];
  /** Course materials follow their document ID even when they move to another library. */
  excludeDocumentIds?: string[];
  onPick: (book: PickerBook) => void;
  onClose?: () => void;
}) {
  const { t } = useTranslation();
  const [query, setQuery] = useState("");
  const [kb, setKb] = useState(ALL);
  const [active, setActive] = useState(0);
  const listId = useId();
  const chipsRef = useRef<HTMLDivElement>(null);
  const libraries = useMemo(() => {
    const seen = new Map<string, string>();
    for (const b of books) {
      const key = bookLibraryKey(b);
      if (!seen.has(key)) seen.set(key, b.kb_name);
    }
    return Array.from(seen.entries(), ([key, name]) => ({ key, name }));
  }, [books]);
  const showChips = libraries.length >= 2;
  const activeKb = showChips && libraries.some((lib) => lib.key === kb) ? kb : ALL;

  const excludedSet = useMemo(() => new Set(exclude), [exclude]);
  const excludedDocuments = useMemo(() => new Set(excludeDocumentIds), [excludeDocumentIds]);
  const documentCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const book of books) {
      if (book.document_id) {
        counts.set(book.document_id, (counts.get(book.document_id) ?? 0) + 1);
      }
    }
    return counts;
  }, [books]);
  const available = useMemo(
    () =>
      books.filter(
        (b) =>
          (!b.document_id || !excludedDocuments.has(b.document_id)) &&
          !isBookExcluded(b, excludedSet),
      ),
    [books, excludedSet, excludedDocuments],
  );
  const disabledBook = (book: PickerBook) =>
    isBookDisabled(book) || (documentCounts.get(book.document_id) ?? 0) > 1;
  const libraryCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const b of available) {
      const key = bookLibraryKey(b);
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    return counts;
  }, [available]);

  const [overflow, setOverflow] = useState({ start: false, end: false });
  const measureChips = useCallback(() => {
    const row = chipsRef.current;
    if (!row) return;
    const start = row.scrollLeft > 1;
    const end = row.scrollLeft + row.clientWidth < row.scrollWidth - 1;
    setOverflow((previous) =>
      previous.start === start && previous.end === end ? previous : { start, end },
    );
  }, []);

  useEffect(() => {
    const row = chipsRef.current;
    if (!row) return;
    measureChips();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => measureChips());
    observer.observe(row);
    return () => observer.disconnect();
  }, [showChips, libraries.length, measureChips]);

  const scrollChips = useCallback(
    (direction: 1 | -1) => {
      const row = chipsRef.current;
      if (!row) return;
      const maxScroll = Math.max(0, row.scrollWidth - row.clientWidth);
      const step = Math.max(120, Math.round(row.clientWidth * 0.8));
      const rawTarget = row.scrollLeft + direction * step;
      // Snap to 0 when scrolling left near the start so the leftmost chip is never left clipped.
      const target = rawTarget <= 2 ? 0 : Math.min(maxScroll, rawTarget);
      if (typeof row.scrollBy === "function") {
        row.scrollBy({ left: target - row.scrollLeft, behavior: "smooth" });
      } else {
        row.scrollLeft = target;
      }
      // Compute overflow from `target` rather than re-reading `row.scrollLeft`, which lags during smooth scroll.
      setOverflow({
        start: target > 1,
        end: target + row.clientWidth < row.scrollWidth - 1,
      });
    },
    [],
  );

  const q = query.trim().toLowerCase();
  const shown = available.filter(
    (b) =>
      (activeKb === ALL || bookLibraryKey(b) === activeKb) &&
      (!q ||
        `${b.title} ${b.path ?? ""} ${b.kb_name} ${(b.authors ?? []).join(" ")}`
          .toLowerCase()
          .includes(q)),
  );

  // The highlighted result; it falls back to the first when the list shrinks under it.
  const current = shown.length ? Math.min(active, shown.length - 1) : -1;
  const optionId = (i: number) => `${listId}-option-${i}`;
  // Keep the highlighted result visible while moving with the arrow keys.
  useEffect(() => {
    if (current >= 0) document.getElementById(`${listId}-option-${current}`)?.scrollIntoView?.({ block: "nearest" });
  }, [current, listId]);

  // A plain vertical wheel over the chips scrolls them sideways; a trackpad's
  // horizontal gesture (or shift+wheel) already arrives as deltaX. Native
  // `wheel` so the dialog behind the row does not also scroll.
  useEffect(() => {
    const row = chipsRef.current;
    if (!row) return;
    const onWheel = (e: WheelEvent) => {
      if (row.scrollWidth <= row.clientWidth) return;
      const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
      if (!delta) return;
      // Firefox reports line/page deltas outside a trackpad.
      const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? row.clientWidth : 1;
      e.preventDefault();
      row.scrollLeft += delta * unit;
    };
    row.addEventListener("wheel", onWheel, { passive: false });
    return () => row.removeEventListener("wheel", onWheel);
  }, [showChips]);

  return (
    <div
      role="group"
      aria-label={label}
      className="min-w-0 max-w-full rounded-xl border border-border bg-card p-2"
      data-testid="book-picker"
    >
      <div className="flex items-center gap-2">
        <label className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-lg border border-border bg-background px-3 focus-within:ring-2 focus-within:ring-ring">
          <Search aria-hidden size={16} className="shrink-0 text-muted-foreground" />
          <input
            // The search field is the way in: it takes focus when the picker opens.
            autoFocus
            type="text"
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={current >= 0 ? optionId(current) : undefined}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                if (!shown.length) return;
                const step = e.key === "ArrowDown" ? 1 : -1;
                setActive((current + step + shown.length) % shown.length);
              }
              if (e.key === "Enter" && !e.nativeEvent.isComposing) {
                e.preventDefault();
                if (current >= 0 && !disabledBook(shown[current])) onPick(shown[current]);
              }
              if (e.key === "Escape" && onClose) {
                e.stopPropagation();
                onClose();
              }
            }}
            placeholder={t("Search book titles")}
            aria-label={label}
            autoComplete="off"
            className="h-9 min-w-0 flex-1 bg-transparent text-sm text-foreground outline-hidden placeholder:text-muted-foreground"
          />
        </label>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label={t("Close")}
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
          >
            <X aria-hidden size={16} />
          </button>
        )}
      </div>

      {showChips && (
        <div className="mt-2 flex min-w-0 items-center gap-1">
          {(overflow.start || overflow.end) && (
            <button
              type="button"
              disabled={!overflow.start}
              aria-label={t("Previous")}
              data-testid="book-picker-kb-arrow-start"
              onClick={() => scrollChips(-1)}
              className="inline-flex h-8 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-35"
            >
              <ChevronLeft size={16} strokeWidth={1.8} aria-hidden />
            </button>
          )}
          <div
            ref={chipsRef}
            onScroll={measureChips}
            className="hide-scrollbar flex min-w-0 flex-1 gap-2 overflow-x-auto pb-1"
            role="group"
            aria-label={t("Knowledge base")}
            data-testid="book-picker-kb-chips"
          >
            {[{ key: ALL, name: t("All") }, ...libraries].map((lib) => {
              const count = lib.key === ALL ? available.length : (libraryCounts.get(lib.key) ?? 0);
              const chipLabel = lib.name;
              return (
                <button
                  key={lib.key}
                  type="button"
                  aria-pressed={activeKb === lib.key}
                  aria-label={`${chipLabel} ${count}`}
                  onClick={() => {
                    setKb(lib.key);
                    setActive(0);
                  }}
                  // Tabbing to a chip outside the visible span brings it into view.
                  onFocus={(e) => e.currentTarget.scrollIntoView?.({ block: "nearest", inline: "nearest" })}
                  className={cn(
                    "inline-flex min-h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-3 text-sm transition-colors focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring",
                    activeKb === lib.key
                      ? "border-primary bg-primary/10 font-medium text-foreground"
                      : "border-border text-muted-foreground hover:bg-muted hover:text-foreground",
                  )}
                >
                  <span>{chipLabel}</span>
                  <span className="text-xs tabular-nums opacity-75">{count}</span>
                </button>
              );
            })}
          </div>
          {(overflow.start || overflow.end) && (
            <button
              type="button"
              disabled={!overflow.end}
              aria-label={t("Next")}
              data-testid="book-picker-kb-arrow-end"
              onClick={() => scrollChips(1)}
              className="inline-flex h-8 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-35"
            >
              <ChevronRight size={16} strokeWidth={1.8} aria-hidden />
            </button>
          )}
        </div>
      )}

      <div className="mt-2 max-h-72 overflow-y-auto" data-testid="book-picker-results">
        {loading ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">{t("Loading…")}</p>
        ) : error ? (
          <p role="alert" className="px-2 py-3 text-sm text-destructive">
            {error}
          </p>
        ) : shown.length === 0 ? (
          <p className="px-2 py-3 text-sm text-muted-foreground">
            {books.length === 0 ? t("No books in the knowledge bases yet") : t("No matching books")}
          </p>
        ) : (
          <ul role="listbox" id={listId} aria-label={label}>
            {shown.map((b, i) => {
              const duplicate = Boolean(b.document_id && (documentCounts.get(b.document_id) ?? 0) > 1);
              const disabled = disabledBook(b);
              const statusLabel = duplicate ? t("Unavailable") : disabled ? t(b.status || "Processing") : "";
              const meta = [
                statusLabel,
                b.edition ? t("Edition {{n}}", { n: b.edition }) : "",
                formatAuthors(b.authors, b.authors_et_al, t),
              ]
                .filter(Boolean)
                .join(" · ");
              return (
                <li
                  key={b.document_id ? bookKey(b) : `${bookKey(b)}${b.title}\u0000${i}`}
                  id={optionId(i)}
                  role="option"
                  aria-selected={i === current}
                  aria-disabled={disabled || undefined}
                  onClick={() => {
                    if (!disabled) onPick(b);
                  }}
                  onMouseEnter={() => setActive(i)}
                  className={cn(
                    "flex min-h-11 flex-col justify-center rounded-lg px-2 py-2",
                    disabled ? "cursor-not-allowed opacity-60" : "cursor-pointer",
                    !disabled && i === current && "bg-muted",
                  )}
                >
                  <span className="break-words text-sm text-foreground">{b.title}</span>
                  {meta && <span className="text-xs text-muted-foreground">{meta}</span>}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
