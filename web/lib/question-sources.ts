// MIT-licensed project file (not derived from DeepTutor sources).
import type {
  DisplayMode,
  PageRangeOrigin,
  QuestionSource,
  SourceInput,
  SourceKind,
  SourceStats,
  Verifiability,
} from "./question-sources-api";

export const DISPLAY_MODES: DisplayMode[] = ["original", "translated", "bilingual"];

/**
 * The source kinds this build can register and pose. Rows written by older releases may still carry a kind
 * that is no longer here; they stay readable but are never posed.
 */
export const SOURCE_KINDS: SourceKind[] = [
  "textbook",
  "companion",
  "third_party",
  "final_exam",
  "postgrad_exam",
  "workbook",
];
export const isSourceKind = (kind: string): kind is SourceKind => SOURCE_KINDS.includes(kind as SourceKind);

/** English i18n keys for the closed vocabularies of the question bank; render them through `t()`. */
export const KIND_LABEL: Record<string, string> = {
  textbook: "Textbook exercises",
  companion: "Companion workbook",
  third_party: "Third-party problem set",
  final_exam: "Final exam",
  postgrad_exam: "Postgraduate exam",
  workbook: "Workbook",
};

export const DISPLAY_MODE_LABEL: Record<DisplayMode, string> = {
  original: "Original",
  translated: "Translated",
  bilingual: "Bilingual",
};

export const QTYPE_LABEL: Record<string, string> = {
  choice: "Choice",
  fill: "Fill in the blank",
  calculation: "Calculation",
  short: "Short answer",
  essay: "Essay",
  proof: "Proof",
  synthesis: "Synthesis",
  design: "Design",
};

export const ORIGIN_LABEL: Record<string, string> = {
  official: "Official solution",
  in_book: "In-book solution",
  companion: "Companion solution",
  third_party: "Third-party solution",
  ai_generated: "AI generated",
};

export const VERIFICATION_LABEL: Record<string, string> = {
  pending: "Pending verification",
  verified: "Verified",
  failed: "Verification failed",
};

export const STATUS_LABEL: Record<string, string> = {
  draft: "Draft",
  active: "Active",
  stale: "Stale",
  retired: "Retired",
};

export const ANSWER_STATUS_LABEL: Record<string, string> = {
  official: "Official answer",
  in_book: "In-book answer",
  none: "No answer",
};

export function emptySourceInput(): SourceInput {
  return {
    name: "",
    kind: "textbook",
    subject: "",
    kb_name: "",
    document_key: "",
    solution_kb_name: "",
    solution_document_key: "",
    edition: "",
    url: "",
    license: "",
    attribution: "",
    exercises_include_answers: false,
    display_mode: "original",
    answer_page_index_ranges: [],
    answer_page_origin: "manual",
    answer_page_confidence: null,
    printed_page_one_index: null,
    chapter_page_ranges: [],
  };
}

export function inputFromSource(source: QuestionSource): SourceInput {
  return {
    name: source.name,
    // The stored kind travels untouched. A kind this build no longer accepts is the form's problem to resolve
    // (it asks for a book first); a name-only save must never re-register the row under a guessed kind.
    kind: source.kind,
    subject: source.subject,
    kb_name: source.kb_name ?? "",
    document_key: source.document_key ?? "",
    solution_kb_name: source.solution_kb_name ?? "",
    solution_document_key: source.solution_document_key ?? "",
    edition: source.edition,
    url: source.url,
    license: source.license,
    attribution: source.attribution,
    exercises_include_answers: source.exercises_include_answers ?? false,
    display_mode: source.display_mode,
    answer_page_index_ranges: (source.answer_page_index_ranges ?? []).map(
      ([start, end]) => [start, end] as [number, number],
    ),
    answer_page_origin: source.answer_page_origin ?? "manual",
    answer_page_confidence: source.answer_page_confidence ?? null,
    printed_page_one_index: source.printed_page_one_index ?? null,
    chapter_page_ranges: source.chapter_page_ranges ?? [],
  };
}

/** What each verifiability grade means for the administrator, as i18n keys (hint shown on hover). */
export const VERIFIABILITY_INFO: Record<Verifiability, { label: string; hint: string }> = {
  V1: {
    label: "Checkable by program",
    hint: "Choice, fill-in-the-blank and calculation questions whose result can be substituted back.",
  },
  V2: {
    label: "Checkable against the textbook",
    hint: "Definition, mechanism and process questions.",
  },
  V3: {
    label: "Open-ended",
    hint: "Proofs, designs and similar. Practice only, not scored.",
  },
};

export function verifiabilityCounts(stats: SourceStats): { key: Verifiability; count: number }[] {
  const keys: Verifiability[] = ["V1", "V2", "V3"];
  return keys.map((key) => ({ key, count: stats.verifiability[key] ?? 0 }));
}

/**
 * The four summary numbers, all counts: the questions (and how many of them are active), the
 * scorable ones, the unverified ones (no official or verified solution) and the out-of-date ones
 * (their book changed since import).
 */
export function summaryCounts(stats: SourceStats): {
  total: number;
  active: number;
  scorable: number;
  unverified: number;
  stale: number;
} {
  return {
    total: stats.total,
    active: stats.by_status.active,
    scorable: stats.gradable,
    unverified: Math.max(0, stats.total - stats.with_usable_solution),
    stale: stats.stale_count,
  };
}

/** The book file name of a source bound to a knowledge base, without any folder part. */
export function bookName(source: Pick<QuestionSource, "document_key">): string {
  const key = source.document_key ?? "";
  return key.split("/").pop() ?? key;
}

/** Book titles that read like a companion workbook rather than the textbook itself. */
const COMPANION_TITLE = /习题集|习题册|练习册|学习指导|辅导|workbook|study guide|companion|problem book/i;

/**
 * The kind a chosen book suggests: a companion workbook when its title or file name reads like one, otherwise a
 * textbook. Only the book's own name counts, not the folders it sits in.
 */
export function kindFromBook(title: string, documentKey: string): "companion" | "textbook" {
  const file = documentKey.split("/").pop() ?? documentKey;
  return COMPANION_TITLE.test(`${title} ${file}`) ? "companion" : "textbook";
}

/** Kinds that belong to a book in a knowledge base: the form asks for the knowledge base and the book. */
export const BOOK_KINDS: SourceKind[] = ["textbook", "companion"];
export const needsBook = (kind: SourceKind): boolean => BOOK_KINDS.includes(kind);
/**
 * Below this detection confidence a page range is worth a second look: the source list shows 「待核对」 and the
 * editor opens with the page-range section expanded.
 */
export const LOW_CONFIDENCE = 0.8;

const isUncertain = (origin: PageRangeOrigin | undefined, confidence: number | null | undefined): boolean =>
  origin === "auto" && typeof confidence === "number" && confidence < LOW_CONFIDENCE;

/**
 * Whether a source's answer pages need the administrator's review: the importer detected them with low confidence.
 * Chapters come from the book's chapter tree, so a missing chapter page span is no longer a problem, and a
 * source whose answers are elsewhere or absent has no answer pages to check.
 */
export function needsCheck(source: QuestionSource): boolean {
  if (!needsBook(source.kind) || !source.kb_name || !source.document_key) return false;
  if (answerPlaceOf(source) !== "inside") return false;
  return isUncertain(source.answer_page_origin, source.answer_page_confidence);
}

/** 「答案在哪里？」: another book, this book's own answer pages, or nowhere. */
export type AnswerPlace = "book" | "inside" | "none";

/**
 * Where a stored source keeps its answers. The answer book wins, as it does in the answer lookup; answer pages
 * without the 「含答案」 flag (an older source) still mean the answers are in this book.
 */
export function answerPlaceOf(
  source: Pick<QuestionSource, "solution_document_key" | "exercises_include_answers" | "answer_page_index_ranges">,
): AnswerPlace {
  if (source.solution_document_key) return "book";
  if (source.exercises_include_answers || (source.answer_page_index_ranges ?? []).length > 0) return "inside";
  return "none";
}

/**
 * Text a preview row shows for the source's display mode: original is the
 * authoritative stem, translated falls back to it when no translation exists,
 * and bilingual lists both. `translated` is the machine translation.
 */
export function stemsForMode(
  mode: DisplayMode,
  stem: string,
  translated: string,
): { text: string; machineTranslated: boolean }[] {
  if (mode === "original" || !translated) {
    return [{ text: stem, machineTranslated: false }];
  }
  if (mode === "translated") {
    return [{ text: translated, machineTranslated: true }];
  }
  return [
    { text: stem, machineTranslated: false },
    { text: translated, machineTranslated: true },
  ];
}
