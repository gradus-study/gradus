"use client";
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { BookPicker, bookKey, type PickerBook } from "@/components/knowledge/BookPicker";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { listLibraryBooks, type QuestionSource, type SourceInput } from "@/lib/question-sources-api";
import {
  DISPLAY_MODES,
  DISPLAY_MODE_LABEL,
  answerPlaceOf,
  emptySourceInput,
  bookName,
  inputFromSource,
  isSourceKind,
  needsBook,
  type AnswerPlace,
} from "@/lib/question-sources";
import {
  draftFromSource,
  draftHasPages,
  emptyRangesDraft,
  rangesPayload,
  validateRanges,
} from "@/lib/question-sources-pages";
import { AnswerPagesEditor } from "./PageRangesEditor";

interface Props {
  open: boolean;
  /** The source being edited, or null to register a new one. */
  source: QuestionSource | null;
  /** Kept for the list's 「待核对」 badge: the answer pages are always on screen when the answers are in the book. */
  expandPageRanges?: boolean;
  busy: boolean;
  error: string;
  onSubmit: (input: SourceInput) => void;
  onCancel: () => void;
}

const fieldClass =
  "w-full rounded-lg border border-input bg-background px-3 py-2 text-sm text-foreground " +
  "placeholder:text-muted-foreground focus:outline-hidden focus:ring-2 focus:ring-ring";

/**
 * Register or edit a question source, in the order the administrator answers it: the name, the book with the
 * exercises, and 「答案在哪里？」 (another book, this book's own answer pages, or none). Chapters come from the
 * book's chapter tree, so there are no chapter page numbers to type; the licence and attribution stay optional
 * plain metadata (sources are the deployer's own registered books).
 */
export function SourceFormDialog(props: Props) {
  if (!props.open) return null;
  // Keyed so each opening starts from the source's own values, not from the last edit.
  return <SourceForm key={`${props.source?.source_id ?? "new"}:${props.expandPageRanges ? "ranges" : ""}`} {...props} />;
}

function Help({ children }: { children: React.ReactNode }) {
  return <span className="mt-1 block text-xs text-muted-foreground">{children}</span>;
}

type BookRef = { kb_name: string; document_key: string };

/**
 * A book chosen with the book picker: the chosen book with 「更换」 (and 「移除」 when optional), or a button that
 * opens the picker in place.
 */
function BookField({
  label,
  ariaLabel,
  value,
  books,
  loading,
  error,
  optional = false,
  exclude,
  edition,
  onEdition,
  onChange,
}: {
  label?: string;
  ariaLabel?: string;
  value: BookRef | null;
  books: PickerBook[];
  loading: boolean;
  error: string;
  optional?: boolean;
  exclude?: BookRef | null;
  /** The source's edition, shown with the chosen book and editable in place (question book only). */
  edition?: string;
  onEdition?: (edition: string) => void;
  onChange: (book: PickerBook | null) => void;
}) {
  const { t } = useTranslation();
  const [editingEdition, setEditingEdition] = useState(false);
  const [open, setOpen] = useState(false);
  // After the picker closes, focus goes back to the button that opened it.
  const trigger = useRef<HTMLButtonElement>(null);
  const [returnFocus, setReturnFocus] = useState(false);
  useEffect(() => {
    if (!open && returnFocus) trigger.current?.focus();
  }, [open, returnFocus]);
  const close = () => {
    setReturnFocus(true);
    setOpen(false);
  };
  const chosen = value ? books.find((b) => bookKey(b) === bookKey(value)) : undefined;
  const libraries = new Set(books.map((b) => b.kb_name)).size;
  const shownEdition = onEdition ? (edition ?? "").trim() : chosen?.edition ?? "";
  const editionText = /^\d+$/.test(shownEdition) ? t("Edition {{n}}", { n: shownEdition }) : shownEdition;
  // The book's own page count, when its record has one, saves a trip to the file.
  const pagesText = chosen?.page_count ? t("{{count}} pages", { count: chosen.page_count }) : "";
  const meta = [editionText, pagesText, chosen ? (libraries >= 2 ? chosen.kb_name : "") : value?.kb_name ?? ""]
    .filter(Boolean)
    .join(" · ");
  const linkButton =
    "min-h-11 shrink-0 rounded-lg px-2 text-sm text-foreground hover:bg-muted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring";

  return (
    <div className="min-w-0 text-sm">
      {label ? <span className="mb-1 block text-muted-foreground">{label}</span> : null}
      {open ? (
        <BookPicker
          books={books}
          label={ariaLabel ?? label ?? t("Choose a book")}
          loading={loading}
          error={error}
          exclude={exclude ? [bookKey(exclude)] : []}
          onPick={(book) => {
            close();
            onChange(book);
          }}
          onClose={close}
        />
      ) : value ? (
        <div className="rounded-lg border border-border bg-background px-3 py-2" data-testid="chosen-book">
        <div className="flex items-center gap-2">
          <span className="min-w-0 flex-1">
            <span className="block break-words text-foreground">{chosen?.title ?? bookName(value)}</span>
            {(meta || onEdition) && (
              <span className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
                {meta && <span data-testid="chosen-book-meta">{meta}</span>}
                {onEdition && !editingEdition && (
                  <button
                    type="button"
                    onClick={() => setEditingEdition(true)}
                    aria-label={t("Edit edition")}
                    className="min-h-11 rounded text-xs text-foreground underline-offset-2 hover:underline focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {t("Modify")}
                  </button>
                )}
              </span>
            )}
          </span>
          <button ref={trigger} type="button" className={linkButton} onClick={() => setOpen(true)}>
            {t("Change")}
          </button>
          {optional && (
            <button
              type="button"
              className={linkButton}
              onClick={() => {
                setReturnFocus(true);
                onChange(null);
              }}
            >
              {t("Remove")}
            </button>
          )}
        </div>
        {onEdition && editingEdition && (
          <input
            autoFocus
            aria-label={t("Edition")}
            className={`${fieldClass} mt-2`}
            value={edition ?? ""}
            onChange={(e) => onEdition(e.target.value)}
            onBlur={() => setEditingEdition(false)}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === "Escape") {
                e.preventDefault();
                e.stopPropagation();
                setEditingEdition(false);
              }
            }}
            placeholder={t("e.g. 4")}
          />
        )}
        </div>
      ) : (
        <button
          ref={trigger}
          type="button"
          onClick={() => setOpen(true)}
          className="flex min-h-10 w-full items-center rounded-lg border border-dashed border-input px-3 text-left text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
        >
          {t("Choose a book")}
        </button>
      )}
    </div>
  );
}

function SourceForm({ source, busy, error, onSubmit, onCancel }: Props) {
  const { t } = useTranslation();
  const [form, setForm] = useState<SourceInput>(() => (source ? inputFromSource(source) : emptySourceInput()));
  const [place, setPlace] = useState<AnswerPlace>(() => (source ? answerPlaceOf(source) : "book"));
  const [books, setBooks] = useState<PickerBook[]>([]);
  const [booksLoading, setBooksLoading] = useState(true);
  const [lookupError, setLookupError] = useState("");
  // The answer pages as typed and the state the dialog opened with (for "unsaved changes"); a save attempt shows
  // the inline problems.
  const [ranges, setRanges] = useState(() => (source ? draftFromSource(source) : emptyRangesDraft()));
  const [rangesBaseline] = useState(() => (source ? draftFromSource(source) : emptyRangesDraft()));
  const [showProblems, setShowProblems] = useState(false);
  const [focusToken, setFocusToken] = useState(0);
  const [bookChange, setBookChange] = useState<PickerBook | null>(null);
  // Name and edition follow the chosen book until the administrator sets them.
  const [nameTyped, setNameTyped] = useState(() => !!source);
  const [editionTyped, setEditionTyped] = useState(() => !!source);

  const initial = source ? inputFromSource(source) : emptySourceInput();
  const initialPlace: AnswerPlace = source ? answerPlaceOf(source) : "book";
  // Compared as data: the page ranges are arrays, so an identity check would always read as a change.
  const dirty =
    place !== initialPlace ||
    JSON.stringify(form) !== JSON.stringify(initial) ||
    JSON.stringify(ranges) !== JSON.stringify(rangesBaseline);

  // Escape, like a backdrop click, closes only while nothing has changed: it must not discard edits.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // While the book-change question is up, Escape answers that question only.
      if (e.key === "Escape" && !busy && !dirty && !bookChange) onCancel();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [busy, dirty, bookChange, onCancel]);

  // A row of a kind this build dropped (an old open-bank import) cannot be saved back as it is. It opens with the
  // book picker, and only a freshly chosen book re-registers it under a supported kind; a name-only save is refused.
  const unsupportedKind = !isSourceKind(form.kind);
  const [reRegistered, setReRegistered] = useState(() => !source || isSourceKind(source.kind));
  const bookKind = needsBook(form.kind) || unsupportedKind;

  useEffect(() => {
    if (!bookKind) return;
    let cancelled = false;
    listLibraryBooks()
      .then((list) => {
        if (cancelled) return;
        setBooks(list);
        setBooksLoading(false);
      })
      .catch((e) => {
        if (cancelled) return;
        setLookupError(e instanceof Error ? e.message : t("Failed to load books"));
        setBooksLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [bookKind, t]);

  const chosenBook = form.document_key
    ? books.find((b) => bookKey(b) === bookKey({ kb_name: form.kb_name, document_key: form.document_key }))
    : undefined;
  // A book whose record gives its page count bounds every page number the administrator types.
  const pageCount = chosenBook?.page_count ?? null;
  // Only the answer pages are on screen; they are checked only when the answers are in this book.
  const answerRows = place === "inside" ? ranges : { ...ranges, answer: [] };
  const validation = validateRanges(answerRows, pageCount);

  /** A chosen question book fills the name and edition the administrator has not set. */
  function pickBook(book: PickerBook) {
    setReRegistered(true);
    setForm((f) => ({
      ...f,
      kb_name: book.kb_name,
      document_key: book.document_key,
      name: nameTyped ? f.name : book.title,
      edition: editionTyped ? f.edition : book.edition,
      // The page offset and chapter spans described the old book.
      printed_page_one_index: null,
      chapter_page_ranges: [],
      // A book cannot be its own answer book.
      ...(f.solution_kb_name === book.kb_name && f.solution_document_key === book.document_key
        ? { solution_kb_name: "", solution_document_key: "" }
        : {}),
    }));
  }

  /** A new book means new answer pages: confirm first when any page was entered, then clear them. */
  function chooseBook(book: PickerBook) {
    const same = form.kb_name === book.kb_name && form.document_key === book.document_key;
    if (same) {
      // Re-choosing the stored book is the administrator's confirmation to re-register a source whose kind this
      // build dropped: the book stays, only the kind changes on save.
      if (unsupportedKind) setReRegistered(true);
      return;
    }
    if (draftHasPages(ranges)) {
      setBookChange(book);
      return;
    }
    applyBook(book);
  }

  function applyBook(book: PickerBook) {
    pickBook(book);
    setRanges(emptyRangesDraft());
    setShowProblems(false);
  }

  function choosePlace(next: AnswerPlace) {
    setPlace(next);
    // The answer pages start with one empty 起–止 row to fill in.
    if (next === "inside" && ranges.answer.length === 0) {
      setRanges((draft) => ({ ...draft, answer: [{ start: "", end: "", origin: "manual", confidence: null }] }));
    }
  }

  const bookChosen = !bookKind || (form.kb_name !== "" && form.document_key !== "");
  const answerBookChosen =
    !bookKind || place !== "book" || (form.solution_kb_name !== "" && form.solution_document_key !== "");
  // Answers in this book need at least one page range: without one the whole book would be read as answers.
  const answerPagesGiven =
    !bookKind || place !== "inside" || ranges.answer.some((row) => row.start.trim() !== "" && row.end.trim() !== "");
  const canSave =
    form.name.trim() !== "" &&
    bookChosen &&
    answerBookChosen &&
    answerPagesGiven &&
    (!unsupportedKind || reRegistered) &&
    !busy;
  const set = <K extends keyof SourceInput>(key: K, value: SourceInput[K]) => setForm((f) => ({ ...f, [key]: value }));

  function submit() {
    if (bookKind && !validation.valid) {
      // Nothing is saved with a bad page number: show the problems and land on the first one.
      setShowProblems(true);
      setFocusToken((n) => n + 1);
      return;
    }
    // 「答案在哪里？」 maps onto the stored fields; the lookup order (answer book, then this book) is unchanged.
    const answerBook = bookKind && place === "book";
    const inBook = bookKind && place === "inside";
    const next: SourceInput = {
      ...form,
      kind: unsupportedKind ? "textbook" : form.kind,
      kb_name: bookKind ? form.kb_name : "",
      document_key: bookKind ? form.document_key : "",
      solution_kb_name: answerBook ? form.solution_kb_name : "",
      solution_document_key: answerBook ? form.solution_document_key : "",
      exercises_include_answers: inBook,
      // Page indexes leave the page as 0-based; only answers in this book have pages.
      ...rangesPayload(bookKind ? answerRows : emptyRangesDraft()),
    };
    if (!inBook) {
      next.answer_page_origin = "manual";
      next.answer_page_confidence = null;
    }
    onSubmit(next);
  }

  const placeOptions: { value: AnswerPlace; label: string }[] = [
    {
      value: "book",
      label: t("Another book"),
    },
    {
      value: "inside",
      label: t("In this book"),
    },
    {
      value: "none",
      label: t("No answers"),
    },
  ];

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center bg-[var(--overlay)] sm:items-center sm:px-4"
      role="dialog"
      aria-modal="true"
      aria-label={source ? t("Edit question source") : t("Register question source")}
      // A click on the backdrop closes the dialog only while nothing has been typed: it must not discard edits.
      onClick={() => !busy && !dirty && !bookChange && onCancel()}
    >
      <form
        onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => {
          e.preventDefault();
          if (canSave) submit();
        }}
        className="flex max-h-[92vh] w-full min-w-0 max-w-lg flex-col rounded-t-2xl border border-border bg-card shadow-xl sm:rounded-2xl"
      >
        <div className="flex items-center justify-between border-b border-border px-5 py-4">
          <h2 className="font-sans text-base font-semibold text-foreground">
            {source ? t("Edit question source") : t("Register question source")}
          </h2>
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            aria-label={t("Close")}
            className="inline-flex h-11 w-11 items-center justify-center rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
          >
            <X size={16} />
          </button>
        </div>

        <div className="min-w-0 space-y-4 overflow-y-auto px-5 py-4">
          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">{t("Name")}</span>
            <input
              autoFocus
              className={fieldClass}
              value={form.name}
              onChange={(e) => {
                // Once typed in, the name is the administrator's: later book choices leave it alone.
                setNameTyped(true);
                set("name", e.target.value);
              }}
              placeholder={t("e.g. Linear Algebra, 4th ed. exercises")}
            />
          </label>

          {bookKind && (
            <BookField
              label={t("Book with the exercises")}
              value={form.document_key ? { kb_name: form.kb_name, document_key: form.document_key } : null}
              books={books}
              loading={booksLoading}
              error={lookupError}
              edition={form.edition}
              onEdition={(value) => {
                setEditionTyped(true);
                set("edition", value);
              }}
              onChange={(book) => book && chooseBook(book)}
            />
          )}

          {bookKind && (
            <fieldset className="min-w-0 text-sm" data-testid="answer-place">
              {/* A fieldset defaults to min-inline-size: min-content, which let the
                  answer-book picker push the form past max-w-lg and clip its left
                  side against the centred dialog. */}
              <legend className="mb-2 block text-muted-foreground">{t("Where are the answers?")}</legend>
              <div className="space-y-3">
                {placeOptions.map((option) => (
                  <div key={option.value}>
                    <label className="flex items-start gap-2 text-foreground">
                      <input
                        type="radio"
                        name="answer-place"
                        value={option.value}
                        checked={place === option.value}
                        onChange={() => choosePlace(option.value)}
                        className="mt-0.5 h-4 w-4 accent-[var(--primary)]"
                      />
                      <span>{option.label}</span>
                    </label>
                    {place === option.value && option.value === "book" && (
                      <div className="mt-2 min-w-0 pl-6">
                        <BookField
                          ariaLabel={t("Choose a book")}
                          value={
                            form.solution_document_key
                              ? { kb_name: form.solution_kb_name, document_key: form.solution_document_key }
                              : null
                          }
                          books={books}
                          loading={booksLoading}
                          error={lookupError}
                          exclude={form.document_key ? { kb_name: form.kb_name, document_key: form.document_key } : null}
                          onChange={(book) =>
                            setForm((f) => ({
                              ...f,
                              solution_kb_name: book?.kb_name ?? "",
                              solution_document_key: book?.document_key ?? "",
                            }))
                          }
                        />
                      </div>
                    )}
                    {place === option.value && option.value === "inside" && (
                      <div className="mt-2 pl-6">
                        <AnswerPagesEditor
                          draft={ranges}
                          onChange={setRanges}
                          validation={validation}
                          showProblems={showProblems}
                          focusToken={focusToken}
                        />
                        {!answerPagesGiven && <Help>{t("Enter at least one answer page range.")}</Help>}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </fieldset>
          )}

          {!bookKind && (
            <label className="block text-sm">
              <span className="mb-1 block text-muted-foreground">{t("{{field}} (optional)", { field: t("Edition") })}</span>
              <input
                className={fieldClass}
                value={form.edition}
                onChange={(e) => {
                  setEditionTyped(e.target.value.trim() !== "");
                  set("edition", e.target.value);
                }}
                placeholder={t("e.g. 4")}
              />
            </label>
          )}

          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">{t("Display mode")}</span>
            <select
              className={fieldClass}
              value={form.display_mode}
              onChange={(e) => set("display_mode", e.target.value as SourceInput["display_mode"])}
            >
              {DISPLAY_MODES.map((m) => (
                <option key={m} value={m}>
                  {t(DISPLAY_MODE_LABEL[m])}
                </option>
              ))}
            </select>
          </label>

          {/* Optional metadata: a link to where the source can be found. Enabling never depends on it. */}
          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">
              {t("{{field}} (optional)", { field: t("Web address") })}
            </span>
            <input
              className={fieldClass}
              value={form.url}
              onChange={(e) => set("url", e.target.value)}
              placeholder={t("https://")}
            />
          </label>

          {/* The licence is optional metadata: enabling never depends on it. Attribution overrides the default
              "book name + edition" credit line shown with every question taken from this source. */}
          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">
              {t("{{field}} (optional)", { field: t("License") })}
            </span>
            <input
              className={fieldClass}
              value={form.license}
              onChange={(e) => set("license", e.target.value)}
            />
          </label>

          <label className="block text-sm">
            <span className="mb-1 block text-muted-foreground">{t("Attribution")}</span>
            <input
              className={fieldClass}
              value={form.attribution}
              onChange={(e) => set("attribution", e.target.value)}
            />
          </label>

          {showProblems && !validation.valid && (
            <p role="alert" className="text-xs text-destructive">
              {t("Fix the page ranges: see each row.")}
            </p>
          )}

          {error && (
            <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive">
              {error}
            </p>
          )}
        </div>

        <div className="flex justify-end gap-2 border-t border-border px-5 py-3">
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="min-h-11 rounded-lg border border-border px-3 text-sm text-foreground hover:bg-muted focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring"
          >
            {t("Cancel")}
          </button>
          <button
            type="submit"
            disabled={!canSave}
            className="min-h-11 rounded-lg bg-primary px-3 text-sm text-primary-foreground focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
          >
            {busy ? t("Saving…") : t("Save")}
          </button>
        </div>
      </form>

      <ConfirmDialog
        open={bookChange !== null}
        title={t("Change the book?")}
        confirmLabel={t("Change and clear")}
        tone="danger"
        onConfirm={() => {
          const book = bookChange;
          setBookChange(null);
          if (book) applyBook(book);
        }}
        onCancel={() => setBookChange(null)}
      >
        <p>{t("The answer pages you entered will be cleared.")}</p>
      </ConfirmDialog>
    </div>
  );
}
