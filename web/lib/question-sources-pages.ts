// MIT-licensed project file (not derived from DeepTutor sources).
import type {
  ChapterPageRange,
  PageRangeOrigin,
  QuestionSource,
} from "./question-sources-api";

/**
 * Page ranges as the source editor edits them.
 *
 * The API stores 0-based `page_index` values (the OCR page index); an administrator reads and types PDF page
 * numbers, which are 1-based. Every conversion between the two lives here, so no 0 can reach the screen and no
 * 1-based number can reach the payload.
 */

/** A page index as the administrator sees it: PDF page numbers start at 1. */
export const toPdfPage = (pageIndex: number): number => pageIndex + 1;
/** A PDF page number as the bank stores it. */
export const toPageIndex = (pdfPage: number): number => pdfPage - 1;

/** A page range in the editor: page numbers as typed text, plus who entered them. */
export interface RangeRow {
  start: string;
  end: string;
  origin: PageRangeOrigin;
  /** Detection confidence in 0..1; null when entered by hand. */
  confidence?: number | null;
}

/** A chapter's page range in the editor: the chapter it belongs to plus its pages. */
export interface ChapterRow extends RangeRow {
  chapter_key: string;
  label: string;
}

/** Everything the page-range disclosure holds. */
export interface PageRangesDraft {
  answer: RangeRow[];
  chapters: ChapterRow[];
  /** The PDF page number of printed page 1 as typed, or empty. */
  offset: string;
}

/** A chapter as the editor lists it (from the source's imported chapter catalog). */
export interface CatalogChapter {
  chapter_key: string;
  chapter_label: string;
}

export function emptyRangesDraft(): PageRangesDraft {
  return { answer: [{ start: "", end: "", origin: "manual", confidence: null }], chapters: [], offset: "" };
}

/** The editor's starting state for a source: stored indexes become 1-based page numbers. */
export function draftFromSource(
  source: Pick<
    QuestionSource,
    | "answer_page_index_ranges"
    | "answer_page_origin"
    | "answer_page_confidence"
    | "printed_page_one_index"
    | "chapter_page_ranges"
  >,
): PageRangesDraft {
  const origin = source.answer_page_origin ?? "manual";
  const answer = (source.answer_page_index_ranges ?? []).map(([start, end]) => ({
    start: String(toPdfPage(start)),
    end: String(toPdfPage(end)),
    origin,
    confidence: source.answer_page_confidence ?? null,
  }));
  const chapters = (source.chapter_page_ranges ?? [])
    .filter((span) => span.chapter_key.trim() !== "")
    .map((span) => ({
      chapter_key: span.chapter_key,
      label: span.chapter_key,
      start: String(toPdfPage(span.page_index_start)),
      end: String(toPdfPage(span.page_index_end)),
      origin: span.origin,
      confidence: span.confidence ?? null,
    }));
  return {
    answer,
    chapters,
    offset: source.printed_page_one_index == null ? "" : String(toPdfPage(source.printed_page_one_index)),
  };
}

/**
 * The draft with every chapter of the imported catalog listed, keeping the rows already there (and their page
 * numbers) and adding a blank row for a chapter that has no span yet. Running it twice changes nothing.
 *
 * Items can carry no chapter at all (the empty key, which the rest of the admin UI shows as 「(no chapter)」).
 * There is no chapter to bound there, so it gets no row: a blank key would reach the API as a rejected span.
 */
export function withChapterCatalog(draft: PageRangesDraft, catalog: CatalogChapter[]): PageRangesDraft {
  const known = new Set(draft.chapters.map((row) => row.chapter_key));
  const named = catalog.filter((chapter) => chapter.chapter_key.trim() !== "");
  const added = named
    .filter((chapter) => !known.has(chapter.chapter_key))
    .map((chapter) => ({
      chapter_key: chapter.chapter_key,
      label: chapter.chapter_label || chapter.chapter_key,
      start: "",
      end: "",
      origin: "manual" as PageRangeOrigin,
      confidence: null,
    }));
  const labels = new Map(named.map((chapter) => [chapter.chapter_key, chapter.chapter_label]));
  let renamed = false;
  const chapters = draft.chapters.map((row) => {
    const label = labels.get(row.chapter_key);
    if (!label || label === row.label) return row;
    renamed = true;
    return { ...row, label };
  });
  return added.length || renamed ? { ...draft, chapters: [...chapters, ...added] } : draft;
}

/** Whether the administrator has entered any page at all (the question before changing the book). */
export function draftHasPages(draft: PageRangesDraft): boolean {
  return (
    draft.offset.trim() !== "" ||
    draft.answer.some((row) => row.start.trim() !== "" || row.end.trim() !== "") ||
    draft.chapters.some((row) => row.start.trim() !== "" || row.end.trim() !== "")
  );
}

/** What is wrong with one row's page numbers; the editor renders the message through i18n. */
export type RangeProblem =
  | { kind: "partial" }
  | { kind: "integer" }
  | { kind: "belowOne" }
  | { kind: "beyondBook"; pageCount: number }
  | { kind: "order" }
  | { kind: "overlap"; row: number };

export interface RangeValidation {
  answer: (RangeProblem | null)[];
  chapters: (RangeProblem | null)[];
  offset: RangeProblem | null;
  valid: boolean;
}

const DIGITS = /^\d+$/;

function parsePage(text: string): number | null | undefined {
  // null: blank; undefined: not a whole page number.
  const trimmed = text.trim();
  if (trimmed === "") return null;
  return DIGITS.test(trimmed) ? Number(trimmed) : undefined;
}

/** One row's own problems, before overlaps: both pages, whole numbers, from 1, within the book, start <= end. */
function rowProblem(row: RangeRow, pageCount: number | null): RangeProblem | null {
  const start = parsePage(row.start);
  const end = parsePage(row.end);
  if (start === null && end === null) return null;
  if (start === null || end === null) return { kind: "partial" };
  if (start === undefined || end === undefined) return { kind: "integer" };
  if (start < 1 || end < 1) return { kind: "belowOne" };
  if (pageCount != null && (start > pageCount || end > pageCount)) return { kind: "beyondBook", pageCount };
  if (start > end) return { kind: "order" };
  return null;
}

/** The page a row covers, when both numbers are usable; used for overlap checks. */
function spanOf(row: RangeRow): [number, number] | null {
  const start = parsePage(row.start);
  const end = parsePage(row.end);
  if (typeof start !== "number" || typeof end !== "number" || start > end) return null;
  return [start, end];
}

function validateRows(rows: RangeRow[], pageCount: number | null): (RangeProblem | null)[] {
  const problems: (RangeProblem | null)[] = rows.map((row) => rowProblem(row, pageCount));
  const spans = rows.map(spanOf);
  rows.forEach((_, i) => {
    const own = spans[i];
    if (!own) return;
    for (let j = 0; j < i; j += 1) {
      const other = spans[j];
      if (!other) continue;
      if (own[0] <= other[1] && other[0] <= own[1]) {
        // Both rows point at each other, so neither looks innocent.
        problems[i] ??= { kind: "overlap", row: j + 1 };
        problems[j] ??= { kind: "overlap", row: i + 1 };
      }
    }
  });
  return problems;
}

/**
 * Everything the editor reports inline. Blank rows are not errors (a half-filled book can still be saved),
 * overlaps are reported as errors rather than merged, and the book's page count bounds every number.
 */
export function validateRanges(draft: PageRangesDraft, pageCount: number | null): RangeValidation {
  const answer = validateRows(draft.answer, pageCount);
  const chapters = validateRows(draft.chapters, pageCount);
  const offsetText = draft.offset.trim();
  let offset: RangeProblem | null = null;
  if (offsetText !== "") {
    const page = parsePage(offsetText);
    if (page === undefined) offset = { kind: "integer" };
    else if (page === null || page < 1) offset = { kind: "belowOne" };
    else if (pageCount != null && page > pageCount) offset = { kind: "beyondBook", pageCount };
  }
  const valid = !offset && !answer.some(Boolean) && !chapters.some(Boolean);
  return { answer, chapters, offset, valid };
}

export interface RangesPayload {
  answer_page_index_ranges: [number, number][];
  answer_page_origin: PageRangeOrigin;
  answer_page_confidence: number | null;
  printed_page_one_index: number | null;
  chapter_page_ranges: ChapterPageRange[];
}

/**
 * The validated draft as the API takes it: 0-based indexes, blank rows left out, and the answer pages' origin
 * `auto` only while every entry on the list is still detected, with the lowest confidence that came with one.
 * One edited row makes the whole list the administrator's, which is what the single stored origin can say.
 */
export function rangesPayload(draft: PageRangesDraft): RangesPayload {
  const answer: [number, number][] = [];
  for (const row of draft.answer) {
    const span = spanOf(row);
    if (span) answer.push([toPageIndex(span[0]), toPageIndex(span[1])]);
  }
  const filled = draft.answer.filter((row) => spanOf(row));
  const auto = filled.filter((row) => row.origin === "auto");
  const allAuto = filled.length > 0 && auto.length === filled.length;
  const confidences = auto
    .map((row) => row.confidence)
    .filter((value): value is number => typeof value === "number");
  const chapter_page_ranges: ChapterPageRange[] = [];
  for (const row of draft.chapters) {
    const span = spanOf(row);
    if (span && row.chapter_key.trim() !== "") {
      chapter_page_ranges.push({
        chapter_key: row.chapter_key,
        page_index_start: toPageIndex(span[0]),
        page_index_end: toPageIndex(span[1]),
        origin: row.origin,
        // The API keeps the same invariant: manual carries no confidence, a detection with none reads as 0.
        confidence: row.origin === "auto" ? row.confidence ?? 0 : null,
      });
    }
  }
  const offset = parsePage(draft.offset);
  return {
    answer_page_index_ranges: answer,
    answer_page_origin: allAuto ? "auto" : "manual",
    answer_page_confidence: allAuto ? (confidences.length > 0 ? Math.min(...confidences) : 0) : null,
    printed_page_one_index: typeof offset === "number" ? toPageIndex(offset) : null,
    chapter_page_ranges,
  };
}

/** The printed pages a PDF range falls on, for the muted note beside the row. */
export type PrintedNote = { kind: "none" } | { kind: "range"; start: number; end: number } | null;

/**
 * Printed page numbers beside a PDF range. `offset` is the PDF page that carries printed page 1; a range that
 * lies wholly before it has no printed counterpart and says so. A range that straddles it shows the printed
 * pages it does cover, starting at printed page 1.
 */
export function printedNote(row: RangeRow, offset: string): PrintedNote {
  const span = spanOf(row);
  const first = parsePage(offset);
  // An offset below 1 is not a page: the row's error message is the only thing worth showing then.
  if (!span || typeof first !== "number" || first < 1) return null;
  const start = span[0] - first + 1;
  const end = span[1] - first + 1;
  if (end < 1) return { kind: "none" };
  return { kind: "range", start: Math.max(start, 1), end };
}

/** The answer ranges as text ("312–340", "400"), for the collapsed summary. */
export function answerRangesText(draft: PageRangesDraft): string[] {
  return draft.answer.flatMap((row) => {
    const span = spanOf(row);
    if (!span) return [];
    return [span[0] === span[1] ? String(span[0]) : `${span[0]}–${span[1]}`];
  });
}

/** How many chapters already carry page numbers, for the collapsed summary. */
export function chaptersWithPages(draft: PageRangesDraft): number {
  return draft.chapters.filter((row) => spanOf(row)).length;
}
