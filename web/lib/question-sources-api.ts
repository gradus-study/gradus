// MIT-licensed project file (not derived from DeepTutor sources).
import { apiFetch, apiUrl } from "@/core/http/client";

/**
 * Question-source admin client (`/api/question-bank`, administrator only).
 *
 * Errors keep the backend's `detail.code`.
 */

export type SourceKind =
  | "textbook"
  | "companion"
  | "third_party"
  | "final_exam"
  | "postgrad_exam"
  | "workbook";
export type DisplayMode = "original" | "translated" | "bilingual";
export type Verifiability = "V1" | "V2" | "V3";
/** Who entered a page range: the importer's detection, or the administrator. */
export type PageRangeOrigin = "auto" | "manual";

/**
 * One chapter's page span inside the question book. Indexes are inclusive and 0-based, the same basis as
 * `answer_page_index_ranges`; the editor shows PDF page numbers (1-based) and converts both ways.
 */
export interface ChapterPageRange {
  chapter_key: string;
  page_index_start: number;
  page_index_end: number;
  origin: PageRangeOrigin;
  /** Detection confidence in 0..1; null when the range was entered by hand. */
  confidence?: number | null;
}

/**
 * Read-only status of a source's exercise index: the background job that finds the book's exercise
 * blocks, cuts them into problems and matches answers. `needs_review` lists the chapter titles that failed the
 * self-check and are never posed.
 */
export interface ExerciseIndexSummary {
  status: "building" | "ready" | "failed";
  chapters: number;
  problems: number;
  answers_matched: number;
  needs_review: string[];
  error: string;
  updated_at?: number | null;
}

export interface QuestionSource {
  source_id: string;
  name: string;
  kind: SourceKind;
  subject: string;
  kb_name: string | null;
  document_key: string | null;
  /** The book holding the solutions when it is not the question book; missing from an older backend. */
  solution_kb_name?: string | null;
  solution_document_key?: string | null;
  edition: string;
  url: string;
  license: string;
  attribution: string;
  /** The question book also prints its own answers; missing from a backend that predates it. */
  exercises_include_answers?: boolean;
  display_mode: DisplayMode;
  enabled: boolean;
  import_status: string;
  item_count: number;
  active_count: number;
  /** Active scorable items; missing from a backend that predates it. */
  gradable_count?: number;
  /** Distinct chapters named by the source's items; missing from a backend that predates it. */
  chapter_count?: number;
  /** Answer pages inside the question book, inclusive 0-based page indexes. */
  answer_page_index_ranges?: [number, number][];
  answer_page_origin?: PageRangeOrigin;
  answer_page_confidence?: number | null;
  /** 0-based page index of the PDF page that is printed page 1; null when the offset is unknown. */
  printed_page_one_index?: number | null;
  chapter_page_ranges?: ChapterPageRange[];
  /** Null until the first build; missing from an older backend. */
  exercise_index?: ExerciseIndexSummary | null;
}

export interface SourceInput {
  name: string;
  kind: SourceKind;
  subject: string;
  kb_name: string;
  document_key: string;
  solution_kb_name: string;
  solution_document_key: string;
  edition: string;
  url: string;
  license: string;
  attribution: string;
  exercises_include_answers: boolean;
  display_mode: DisplayMode;
  /** Answer pages inside the question book, inclusive 0-based page indexes. */
  answer_page_index_ranges: [number, number][];
  answer_page_origin: PageRangeOrigin;
  answer_page_confidence: number | null;
  printed_page_one_index: number | null;
  chapter_page_ranges: ChapterPageRange[];
}

export interface SourceStats {
  source_id: string;
  total: number;
  by_status: Record<"draft" | "active" | "stale" | "retired", number>;
  stale_count: number;
  chapters: { chapter_key: string; chapter_label: string; count: number }[];
  /** Items with an official or verified solution. */
  with_usable_solution: number;
  usable_solution_share: number;
  /** Items with any non-failed solution, pending AI-generated ones included. */
  with_any_solution: number;
  any_solution_share: number;
  gradable: number;
  verifiability: Record<Verifiability, number>;
  verification: Record<"pending" | "verified" | "failed", number>;
}

export interface PreviewItem {
  item_id: string;
  source_id: string;
  number_label: string;
  chapter_key: string;
  chapter_label: string;
  section: string;
  ordinal: number;
  stem: string;
  stem_translated: string;
  options: { label: string; body: string }[];
  qtype: string;
  is_proof: boolean;
  verifiability: Verifiability;
  difficulty: string | null;
  answer_status: "official" | "in_book" | "none";
  kind: string;
  status: "draft" | "active" | "stale" | "retired";
  page: number | null;
  gradable: boolean;
  kp_labels?: string[];
}

export interface PreviewSolution {
  origin: string;
  solution_ref: string;
  text: string;
  final_answer: string;
  accepted_answers: string[];
  verification_status: "pending" | "verified" | "failed";
  method: string;
  report: string;
}

export class QuestionSourceError extends Error {
  readonly code: string;
  readonly status: number;
  constructor(code: string, message: string, status: number) {
    super(message);
    this.name = "QuestionSourceError";
    this.code = code;
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await apiFetch(apiUrl(`/api/question-bank${path}`), {
    ...init,
    headers: init?.body
      ? { "Content-Type": "application/json", ...init.headers }
      : init?.headers,
  });
  if (!res.ok) {
    const data = (await res.json().catch(() => ({}))) as {
      detail?: { code?: string; message?: string } | string;
    };
    const detail = data.detail;
    if (detail && typeof detail === "object") {
      throw new QuestionSourceError(
        detail.code ?? "request_failed",
        detail.message ?? res.statusText,
        res.status,
      );
    }
    throw new QuestionSourceError(
      res.status === 403 ? "forbidden" : "request_failed",
      typeof detail === "string" ? detail : res.statusText,
      res.status,
    );
  }
  return (await res.json()) as T;
}

export async function listSources(): Promise<QuestionSource[]> {
  return (await request<{ sources: QuestionSource[] }>("/sources")).sources;
}

export async function createSource(input: SourceInput): Promise<QuestionSource> {
  return (
    await request<{ source: QuestionSource }>("/sources", {
      method: "POST",
      body: JSON.stringify(input),
    })
  ).source;
}

export async function updateSource(
  sourceId: string,
  input: Partial<SourceInput>,
): Promise<QuestionSource> {
  return (
    await request<{ source: QuestionSource }>(
      `/sources/${encodeURIComponent(sourceId)}`,
      {
        method: "PUT",
        body: JSON.stringify(input),
      },
    )
  ).source;
}

export async function setSourceEnabled(
  sourceId: string,
  enabled: boolean,
): Promise<QuestionSource> {
  return (
    await request<{ source: QuestionSource }>(
      `/sources/${encodeURIComponent(sourceId)}/enabled`,
      {
        method: "POST",
        body: JSON.stringify({ enabled }),
      },
    )
  ).source;
}

export function getSourceStats(sourceId: string): Promise<SourceStats> {
  return request<SourceStats>(`/sources/${encodeURIComponent(sourceId)}/stats`);
}

export function listSourceItems(
  sourceId: string,
  opts: { chapterKey?: string | null; limit?: number; offset?: number } = {},
): Promise<{ items: PreviewItem[]; total: number; limit: number; offset: number }> {
  const params = new URLSearchParams();
  // null/undefined = every chapter; "" = items that have no chapter.
  if (opts.chapterKey != null) params.set("chapter_key", opts.chapterKey);
  params.set("limit", String(opts.limit ?? 20));
  params.set("offset", String(opts.offset ?? 0));
  return request(`/sources/${encodeURIComponent(sourceId)}/items?${params}`);
}

export function getItemPreview(
  itemId: string,
): Promise<{ item: PreviewItem; solutions: PreviewSolution[] }> {
  return request(`/items/${encodeURIComponent(itemId)}`);
}

/** A book a source can be bound to, with the title and edition the server suggests for it. */
export interface LibraryBook {
  kb_name: string;
  document_key: string;
  title: string;
  edition: string;
  authors?: string[];
  authors_et_al?: boolean;
  /** Pages of the book file when its bibliographic record says; null or missing otherwise. */
  page_count?: number | null;
}

/** Every book in the administrator's knowledge bases (for the question book and the answer book). */
export async function listLibraryBooks(): Promise<LibraryBook[]> {
  return (await request<{ books?: LibraryBook[] }>("/books")).books ?? [];
}
