import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  DISPLAY_MODE_LABEL,
  KIND_LABEL,
  ORIGIN_LABEL,
  QTYPE_LABEL,
  VERIFICATION_LABEL,
  emptySourceInput,
  inputFromSource,
  isSourceKind,
  kindFromBook,
  stemsForMode,
  summaryCounts,
  verifiabilityCounts,
  needsBook,
  needsCheck,
  answerPlaceOf,
  VERIFIABILITY_INFO,
} from "@/lib/question-sources";
import {
  answerRangesText,
  chaptersWithPages,
  draftFromSource,
  draftHasPages,
  emptyRangesDraft,
  printedNote,
  rangesPayload,
  toPageIndex,
  toPdfPage,
  validateRanges,
  withChapterCatalog,
} from "@/lib/question-sources-pages";
import type { QuestionSource, SourceStats } from "@/lib/question-sources-api";

// Synthetic data only: every name and stem says SYNTH.
const source = (over: Partial<QuestionSource> = {}): QuestionSource => ({
  source_id: "synth-a",
  name: "SYNTH source",
  kind: "textbook",
  subject: "",
  kb_name: null,
  document_key: null,
  edition: "",
  url: "",
  license: "",
  attribution: "",
  display_mode: "original",
  enabled: false,
  import_status: "",
  item_count: 0,
  active_count: 0,
  ...over,
});

const stats = (over: Partial<SourceStats> = {}): SourceStats => ({
  source_id: "synth-a",
  total: 10,
  by_status: { draft: 0, active: 8, stale: 2, retired: 0 },
  stale_count: 2,
  chapters: [
    { chapter_key: "ch01", chapter_label: "SYNTH 1", count: 6 },
    { chapter_key: "ch02", chapter_label: "SYNTH 2", count: 4 },
  ],
  with_usable_solution: 7,
  usable_solution_share: 0.7,
  with_any_solution: 8,
  any_solution_share: 0.8,
  gradable: 3,
  verifiability: { V1: 5, V2: 2, V3: 3 },
  verification: { pending: 1, verified: 5, failed: 1 },
  ...over,
});

test("a new source form starts with the includes-answers option off", () => {
  assert.equal(emptySourceInput().exercises_include_answers, false);
});

test("the edit form round-trips a source, turning missing bindings into empty text", () => {
  const form = inputFromSource(source({ kb_name: "kb-x", document_key: null }));
  assert.equal(form.kb_name, "kb-x");
  assert.equal(form.document_key, "");
});

test("the edit form never guesses a kind: it carries the stored one, supported or not", () => {
  // The API has no open-bank kinds. A legacy row keeps its kind in the form, so a name-only
  // save is refused by the API instead of silently re-registering the row under a supported kind.
  const legacy = source({ kind: "open_bank" as QuestionSource["kind"] });
  assert.equal(isSourceKind(legacy.kind), false);
  assert.equal(inputFromSource(legacy).kind, "open_bank");
  assert.equal(isSourceKind("third_party"), true);
  assert.equal(inputFromSource(source({ kind: "third_party" })).kind, "third_party");
});

test("the edit form round-trips the licence and attribution it does not edit elsewhere", () => {
  const form = inputFromSource(
    source({ license: "SYNTH-LICENCE", attribution: "SYNTH authors", url: "https://x.example/book" }),
  );
  assert.deepEqual([form.license, form.attribution, form.url], [
    "SYNTH-LICENCE",
    "SYNTH authors",
    "https://x.example/book",
  ]);
});

test("verifiability is reported as counts with a meaning, never as V-grades or shares", () => {
  assert.deepEqual(
    verifiabilityCounts(stats()).map((s) => [s.key, s.count]),
    [
      ["V1", 5],
      ["V2", 2],
      ["V3", 3],
    ],
  );
  const labels = Object.values(VERIFIABILITY_INFO).map((v) => v.label);
  assert.deepEqual(labels, ["Checkable by program", "Checkable against the textbook", "Open-ended"]);
  for (const label of labels) assert.ok(!/V\d/.test(label));
});

test("the four summary figures are all counts", () => {
  assert.deepEqual(summaryCounts(stats()), { total: 10, active: 8, scorable: 3, unverified: 3, stale: 2 });
  const empty = summaryCounts(stats({ total: 0, with_usable_solution: 0, gradable: 0, stale_count: 0 }));
  assert.deepEqual([empty.scorable, empty.unverified, empty.stale], [0, 0, 0]);
});

test("a book whose title reads like a workbook suggests the companion kind", () => {
  assert.equal(kindFromBook("SYNTH 线性代数学习指导", "synth.pdf"), "companion");
  assert.equal(kindFromBook("SYNTH Algebra", "synth-workbook.pdf"), "companion");
  assert.equal(kindFromBook("SYNTH Algebra", "synth-algebra.pdf"), "textbook");
  // A folder name says nothing about the book inside it.
  assert.equal(kindFromBook("SYNTH Algebra", "workbooks/synth-algebra.pdf"), "textbook");
});

test("the form asks for a book only for book kinds", () => {
  assert.equal(needsBook("textbook"), true);
  assert.equal(needsBook("companion"), true);
  assert.equal(needsBook("workbook"), false);
});

test("display mode picks the stem text and marks machine translation", () => {
  assert.deepEqual(stemsForMode("original", "SYNTH stem", "SYNTH 译"), [
    { text: "SYNTH stem", machineTranslated: false },
  ]);
  assert.deepEqual(stemsForMode("translated", "SYNTH stem", "SYNTH 译"), [
    { text: "SYNTH 译", machineTranslated: true },
  ]);
  assert.deepEqual(stemsForMode("bilingual", "SYNTH stem", "SYNTH 译"), [
    { text: "SYNTH stem", machineTranslated: false },
    { text: "SYNTH 译", machineTranslated: true },
  ]);
  // No translation yet: every mode falls back to the original.
  assert.deepEqual(stemsForMode("translated", "SYNTH stem", ""), [
    { text: "SYNTH stem", machineTranslated: false },
  ]);
});

test("every label the page renders has English and Chinese locale entries", () => {
  const read = (lang: string) =>
    JSON.parse(readFileSync(path.resolve(process.cwd(), `locales/${lang}/app.json`), "utf8")) as Record<string, string>;
  const en = read("en");
  const zh = read("zh");
  const labels = [
    ...Object.values(KIND_LABEL),
    ...Object.values(DISPLAY_MODE_LABEL),
    ...Object.values(QTYPE_LABEL),
    ...Object.values(ORIGIN_LABEL),
    ...Object.values(VERIFICATION_LABEL),
    ...Object.values(VERIFIABILITY_INFO).flatMap((v) => [v.label, v.hint]),
  ];
  for (const label of labels) {
    assert.ok(label in en, `en is missing ${label}`);
    assert.ok(label in zh, `zh is missing ${label}`);
  }
});

test("page numbers are 1-based on screen and 0-based in the payload", () => {
  assert.equal(toPdfPage(0), 1);
  assert.equal(toPdfPage(311), 312);
  assert.equal(toPageIndex(1), 0);
  assert.equal(toPageIndex(312), 311);

  const draft = draftFromSource(
    source({ answer_page_index_ranges: [[311, 339]], printed_page_one_index: 9, chapter_page_ranges: [
      { chapter_key: "ch01", page_index_start: 0, page_index_end: 31, origin: "manual", confidence: null },
    ] }),
  );
  assert.deepEqual([draft.answer[0].start, draft.answer[0].end], ["312", "340"]);
  assert.equal(draft.offset, "10");
  assert.deepEqual([draft.chapters[0].start, draft.chapters[0].end], ["1", "32"]);
  const payload = rangesPayload(draft);
  assert.deepEqual(payload.answer_page_index_ranges, [[311, 339]]);
  assert.equal(payload.printed_page_one_index, 9);
  assert.deepEqual(payload.chapter_page_ranges, [
    { chapter_key: "ch01", page_index_start: 0, page_index_end: 31, origin: "manual", confidence: null },
  ]);
});

test("the printed page sits beside the PDF page and never before printed page 1", () => {
  const row = { start: "312", end: "340", origin: "manual" as const };
  assert.deepEqual(printedNote(row, "10"), { kind: "range", start: 303, end: 331 });
  assert.deepEqual(printedNote({ ...row, start: "10", end: "10" }, "10"), { kind: "range", start: 1, end: 1 });
  assert.deepEqual(printedNote({ ...row, start: "2", end: "9" }, "10"), { kind: "none" });
  // A range that straddles printed page 1 shows the printed pages it does cover.
  assert.deepEqual(printedNote({ ...row, start: "5", end: "12" }, "10"), { kind: "range", start: 1, end: 3 });
  // Without an offset there is nothing to show.
  assert.equal(printedNote(row, ""), null);
});

test("validation refuses half a range, a reversed range, an overlap and a page past the book", () => {
  const draft = {
    answer: [
      { start: "10", end: "20", origin: "manual" as const },
      { start: "15", end: "25", origin: "manual" as const },
      { start: "30", end: "", origin: "manual" as const },
      { start: "40", end: "30", origin: "manual" as const },
      { start: "1", end: "999", origin: "manual" as const },
      { start: "12.5", end: "13", origin: "manual" as const },
      { start: "0", end: "5", origin: "manual" as const },
    ],
    chapters: [],
    offset: "0",
  };
  const result = validateRanges(draft, 400);
  assert.equal(result.valid, false);
  assert.deepEqual(result.answer[0], { kind: "overlap", row: 2 });
  assert.deepEqual(result.answer[1], { kind: "overlap", row: 1 });
  assert.deepEqual(result.answer[2], { kind: "partial" });
  assert.deepEqual(result.answer[3], { kind: "order" });
  assert.deepEqual(result.answer[4], { kind: "beyondBook", pageCount: 400 });
  assert.deepEqual(result.answer[5], { kind: "integer" });
  assert.deepEqual(result.answer[6], { kind: "belowOne" });
  assert.deepEqual(result.offset, { kind: "belowOne" });
  // Blank rows are tolerated, so a half-filled book can be saved.
  const blank = validateRanges(emptyRangesDraft(), 400);
  assert.equal(blank.valid, true);
});

test("a detected range stays detected until it is edited, and then the answer list is manual", () => {
  const detected = draftFromSource(
    source({ answer_page_index_ranges: [[311, 339]], answer_page_origin: "auto", answer_page_confidence: 0.55 }),
  );
  assert.equal(detected.answer[0].origin, "auto");
  assert.equal(rangesPayload(detected).answer_page_origin, "auto");
  assert.equal(rangesPayload(detected).answer_page_confidence, 0.55);
  const edited = { ...detected, answer: [{ ...detected.answer[0], origin: "manual" as const, confidence: null }] };
  assert.equal(rangesPayload(edited).answer_page_origin, "manual");
  assert.equal(rangesPayload(edited).answer_page_confidence, null);
});

test("one hand-entered row makes the whole answer list manual, and confidence follows the origin", () => {
  const detected = draftFromSource(
    source({
      answer_page_index_ranges: [[0, 9], [20, 29]],
      answer_page_origin: "auto",
      answer_page_confidence: 0.9,
    }),
  );
  const mixed = {
    ...detected,
    answer: [detected.answer[0], { ...detected.answer[1], origin: "manual" as const, confidence: null }],
  };
  const payload = rangesPayload(mixed);
  assert.equal(payload.answer_page_origin, "manual");
  assert.equal(payload.answer_page_confidence, null);
  // A detection with no confidence recorded is sent as 0, the same value the API stores.
  const noConfidence = { ...detected, answer: detected.answer.map((r) => ({ ...r, confidence: null })) };
  assert.equal(rangesPayload(noConfidence).answer_page_origin, "auto");
  assert.equal(rangesPayload(noConfidence).answer_page_confidence, 0);
  const chapters = {
    ...emptyRangesDraft(),
    chapters: [
      { chapter_key: "ch01", label: "SYNTH one", start: "1", end: "9", origin: "manual" as const, confidence: 0.9 },
      { chapter_key: "ch02", label: "SYNTH two", start: "10", end: "19", origin: "auto" as const, confidence: null },
    ],
  };
  assert.deepEqual(
    rangesPayload(chapters).chapter_page_ranges.map((c) => c.confidence),
    [null, 0],
  );
});

test("items without a chapter get no page-range row", () => {
  const merged = withChapterCatalog(emptyRangesDraft(), [
    { chapter_key: "", chapter_label: "" },
    { chapter_key: "ch01", chapter_label: "SYNTH one" },
  ]);
  assert.deepEqual(merged.chapters.map((c) => c.chapter_key), ["ch01"]);
  // A blank key that somehow reached the draft never reaches the payload either.
  const draft = {
    ...merged,
    chapters: [
      ...merged.chapters.map((c) => ({ ...c, start: "1", end: "9" })),
      { chapter_key: " ", label: "", start: "1", end: "9", origin: "manual" as const },
    ],
  };
  assert.deepEqual(rangesPayload(draft).chapter_page_ranges.map((c) => c.chapter_key), ["ch01"]);
});

test("chapter rows come from the imported catalog and keep the pages already entered", () => {
  const start = draftFromSource(
    source({ chapter_page_ranges: [
      { chapter_key: "ch01", page_index_start: 0, page_index_end: 31, origin: "auto", confidence: 0.9 },
    ] }),
  );
  const merged = withChapterCatalog(start, [
    { chapter_key: "ch01", chapter_label: "SYNTH one" },
    { chapter_key: "ch02", chapter_label: "SYNTH two" },
  ]);
  assert.deepEqual(merged.chapters.map((c) => c.label), ["SYNTH one", "SYNTH two"]);
  assert.deepEqual(
    merged.chapters.map((c) => [c.start, c.end, c.origin]),
    [
      ["1", "32", "auto"],
      ["", "", "manual"],
    ],
  );
  assert.equal(withChapterCatalog(merged, [{ chapter_key: "ch01", chapter_label: "SYNTH one" }]), merged);
  assert.equal(chaptersWithPages(merged), 1);
  assert.equal(draftHasPages(start), true);
  assert.equal(draftHasPages(emptyRangesDraft()), false);
});

test("the collapsed summary names the answer ranges", () => {
  const draft = draftFromSource(source({ answer_page_index_ranges: [[311, 339], [399, 399]] }));
  assert.deepEqual(answerRangesText(draft), ["312–340", "400"]);
});

test("a source is marked for review only when its detected answer pages are uncertain", () => {
  const book = (over: Partial<QuestionSource> = {}) =>
    source({
      kb_name: "synth-kb",
      document_key: "synth-book.pdf",
      item_count: 12,
      exercises_include_answers: true,
      answer_page_index_ranges: [[311, 339]],
      ...over,
    });
  assert.equal(needsCheck(book()), false);
  assert.equal(needsCheck(book({ answer_page_origin: "auto", answer_page_confidence: 0.5 })), true);
  // Chapters come from the chapter tree now: a missing chapter span is nothing to review.
  assert.equal(needsCheck(book({ chapter_count: 2, chapter_page_ranges: [] })), false);
  // Answers in another book or no answers at all: no answer pages to check.
  assert.equal(
    needsCheck(
      book({
        solution_document_key: "synth-solutions.pdf",
        answer_page_origin: "auto",
        answer_page_confidence: 0.2,
      }),
    ),
    false,
  );
  assert.equal(needsCheck(book({ exercises_include_answers: false, answer_page_index_ranges: [] })), false);
  // A kind that is not bound to a book has no pages to review.
  assert.equal(needsCheck(source({ kind: "workbook", answer_page_index_ranges: [] })), false);
});

test("the stored fields say where a source's answers are", () => {
  assert.equal(answerPlaceOf(source({ solution_document_key: "synth-solutions.pdf", exercises_include_answers: true })), "book");
  assert.equal(answerPlaceOf(source({ exercises_include_answers: true })), "inside");
  assert.equal(answerPlaceOf(source({ answer_page_index_ranges: [[1, 2]] })), "inside");
  assert.equal(answerPlaceOf(source({ answer_page_index_ranges: [] })), "none");
});
