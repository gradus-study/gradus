import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import QuestionSourcesPage from "@/app/(admin)/admin/question-sources/page";
import { SourceFormDialog } from "@/features/question-sources/components/SourceFormDialog";
import * as api from "@/lib/question-sources-api";
import type { PreviewItem, QuestionSource, SourceStats } from "@/lib/question-sources-api";
import translations from "@/locales/en/app.json";

// One stable `t`, as i18next gives: effects keyed on it must not re-run on every render.
const translate = (key: string, vars?: Record<string, unknown>) => {
  let text = (translations as Record<string, string>)[key] ?? key;
  for (const [k, v] of Object.entries(vars ?? {})) text = text.replace(`{{${k}}}`, String(v));
  return text;
};
const i18nStub = { t: translate, i18n: { language: "en" } };
vi.mock("react-i18next", () => ({ useTranslation: () => i18nStub }));
// The page keeps the open source in `?source=`; this stand-in router keeps the query in memory.
const nav = vi.hoisted(() => {
  let query = "";
  const listeners = new Set<() => void>();
  return {
    router: { replace: () => {}, push: (href: string) => nav.go(href) },
    get: () => query,
    go: (href: string) => {
      query = href.includes("?") ? href.slice(href.indexOf("?") + 1) : "";
      listeners.forEach((l) => l());
    },
    subscribe: (l: () => void) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
  };
});
vi.mock("next/navigation", async () => {
  const { useSyncExternalStore } = await import("react");
  return {
    // Stable like Next's router, so effects keyed on it run once.
    useRouter: () => nav.router,
    useSearchParams: () => new URLSearchParams(useSyncExternalStore(nav.subscribe, nav.get)),
  };
});
vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a
      href={href}
      {...rest}
      onClick={(e) => {
        e.preventDefault();
        nav.go(href);
      }}
    >
      {children}
    </a>
  ),
}));
const authStatus = vi.hoisted(() => ({
  fn: async (): Promise<unknown> => ({ authenticated: true, role: "admin" }),
}));
vi.mock("@/lib/auth", () => ({
  fetchAuthStatus: () => authStatus.fn(),
}));
vi.mock("@/lib/question-sources-api", async (orig) => {
  const actual = await orig<typeof import("@/lib/question-sources-api")>();
  return {
    ...actual,
    listSources: vi.fn(),
    getSourceStats: vi.fn(),
    listSourceItems: vi.fn(),
    getItemPreview: vi.fn(),
    setSourceEnabled: vi.fn(),
    updateSource: vi.fn(),
    createSource: vi.fn(),
    listLibraryBooks: vi.fn(),
  };
});

// Synthetic data only.
const source = (over: Partial<QuestionSource> = {}): QuestionSource => ({
  source_id: "synth-a",
  name: "SYNTH source A",
  kind: "textbook",
  subject: "SYNTH math",
  kb_name: null,
  document_key: null,
  edition: "",
  url: "",
  license: "",
  attribution: "",
  display_mode: "original",
  enabled: false,
  import_status: "",
  item_count: 2,
  active_count: 1,
  gradable_count: 1,
  ...over,
});

const stats: SourceStats = {
  source_id: "synth-a",
  total: 2,
  by_status: { draft: 0, active: 1, stale: 1, retired: 0 },
  stale_count: 1,
  chapters: [{ chapter_key: "ch01", chapter_label: "SYNTH chapter 1", count: 2 }],
  with_usable_solution: 1,
  usable_solution_share: 0.5,
  with_any_solution: 1,
  any_solution_share: 0.5,
  gradable: 1,
  verifiability: { V1: 1, V2: 0, V3: 1 },
  verification: { pending: 0, verified: 1, failed: 0 },
};

const item: PreviewItem = {
  item_id: "item-1",
  source_id: "synth-a",
  number_label: "1.1",
  chapter_key: "ch01",
  chapter_label: "SYNTH chapter 1",
  section: "",
  ordinal: 1,
  stem: "SYNTH stem 1.1",
  stem_translated: "",
  options: [],
  qtype: "short",
  is_proof: false,
  verifiability: "V1",
  difficulty: null,
  answer_status: "official",
  kind: "exercise",
  status: "active",
  page: 3,
  gradable: true,
};

const mocked = vi.mocked(api);

/** A new source the shortest way: a question book, 「没有答案」, and a typed name. */
async function fillNewSource(name: string) {
  fireEvent.click(screen.getAllByText("Choose a book")[0]);
  fireEvent.click(await within(await screen.findByTestId("book-picker-results")).findByText("SYNTH Algebra"));
  fireEvent.click(screen.getByLabelText(/^No answers/));
  fireEvent.change(screen.getByPlaceholderText("e.g. Linear Algebra, 4th ed. exercises"), { target: { value: name } });
}

beforeEach(() => {
  nav.go("/admin/question-sources");
  mocked.listLibraryBooks.mockResolvedValue([
    { kb_name: "synth-kb", document_key: "synth-book-a.pdf", title: "SYNTH Algebra", edition: "4" },
    { kb_name: "synth-kb", document_key: "synth-solutions.pdf", title: "SYNTH Algebra solutions", edition: "" },
    { kb_name: "synth-kb-2", document_key: "synth-guide.pdf", title: "SYNTH Algebra 学习指导", edition: "2" },
  ]);
  authStatus.fn = async () => ({ authenticated: true, role: "admin" });
  mocked.getSourceStats.mockResolvedValue(stats);
  mocked.listSourceItems.mockResolvedValue({ items: [item], total: 1, limit: 10, offset: 0 });
  mocked.getItemPreview.mockResolvedValue({
    item: { ...item, kp_labels: ["kp-1"] },
    solutions: [
      {
        origin: "official",
        solution_ref: "",
        text: "SYNTH worked solution",
        final_answer: "SYNTH-FINAL",
        accepted_answers: [],
        verification_status: "verified",
        method: "",
        report: "",
      },
    ],
  });
});

describe("question sources page", () => {
  it("leads an empty page to registering the first source, with no unavailable entries", async () => {
    mocked.listSources.mockResolvedValue([]);
    render(<QuestionSourcesPage />);
    const empty = await screen.findByTestId("empty-state");
    expect(empty.textContent).toContain("Register your first source");
    expect(screen.queryByText("Import")).toBeNull();
    expect(screen.queryByText(/#\d+/)).toBeNull();
    // One primary action: the header button appears only once there is a list.
    expect(screen.queryByText("Register source")).toBeNull();
  });

  it("shows each source's name, status and counts, and opens its detail", async () => {
    mocked.listSources.mockResolvedValue([source({ item_count: 15, gradable_count: 6 }), source({ source_id: "synth-e", name: "SYNTH empty", item_count: 0, gradable_count: 0 })]);
    render(<QuestionSourcesPage />);
    const list = await screen.findByTestId("source-list");
    expect(list.textContent).toContain("15 questions, 6 scorable");
    expect(list.textContent).toContain("No questions yet");
    expect(screen.queryByTestId("source-stats")).toBeNull();

    fireEvent.click(screen.getByText("SYNTH source A"));
    expect(await screen.findByTestId("source-detail")).toBeTruthy();
    const tiles = await screen.findByTestId("source-stats");
    expect(tiles.textContent).toContain("1/2 questions available");
    expect(tiles.textContent).not.toContain("%");
  });

  it("shows the read-only exercise index status of each source", async () => {
    mocked.listSources.mockResolvedValue([
      source({
        exercise_index: {
          status: "ready",
          chapters: 12,
          problems: 238,
          answers_matched: 231,
          needs_review: ["SYNTH chapter 7"],
          error: "",
        },
      }),
      source({ source_id: "synth-b", name: "SYNTH building", exercise_index: { status: "building", chapters: 0, problems: 0, answers_matched: 0, needs_review: [], error: "" } }),
      source({ source_id: "synth-c", name: "SYNTH failed", exercise_index: { status: "failed", chapters: 0, problems: 0, answers_matched: 0, needs_review: [], error: "no_rules" } }),
      source({ source_id: "synth-d", name: "SYNTH never built", exercise_index: null }),
      source({ source_id: "synth-e", name: "SYNTH old backend" }),
    ]);
    render(<QuestionSourcesPage />);
    await screen.findByTestId("source-list");
    const lines = screen.getAllByTestId("exercise-index-status").map((node) => node.textContent);
    expect(lines).toEqual([
      "12 chapters, 238 exercises, 231 answers matchedNeeds a manual check: SYNTH chapter 7",
      "Finding exercises…",
      "Exercises could not be found in this book",
      "Exercises not found yet",
    ]);
  });

  it("keeps the chapter check and the scoring reasons folded until asked for", async () => {
    mocked.listSources.mockResolvedValue([source()]);
    nav.go("/admin/question-sources?source=synth-a");
    render(<QuestionSourcesPage />);
    const chapters = (await screen.findByTestId("chapter-check")) as HTMLDetailsElement;
    expect(chapters.open).toBe(false);
    expect(chapters.textContent).toContain("Check by chapter");
    expect(chapters.textContent).toContain("SYNTH chapter 1");
    expect((screen.getByTestId("why-not-scored") as HTMLDetailsElement).open).toBe(false);
  });

  it("names the answer book in the detail header only when there is one", async () => {
    mocked.listSources.mockResolvedValue([
      source({ solution_kb_name: "synth-kb", solution_document_key: "sub/synth-solutions.pdf" }),
      source({ source_id: "synth-b", name: "SYNTH plain" }),
    ]);
    nav.go("/admin/question-sources?source=synth-a");
    render(<QuestionSourcesPage />);
    expect(await screen.findByText("Answers in synth-solutions.pdf")).toBeTruthy();
    act(() => nav.go("/admin/question-sources?source=synth-b"));
    await screen.findByRole("heading", { name: "SYNTH plain" });
    expect(screen.queryByText(/^Answers in/)).toBeNull();
  });

  it("tells why a source without questions is empty", async () => {
    mocked.listSources.mockResolvedValue([source({ item_count: 0, active_count: 0 })]);
    mocked.getSourceStats.mockResolvedValue({ ...stats, total: 0, chapters: [] });
    nav.go("/admin/question-sources?source=synth-a");
    render(<QuestionSourcesPage />);
    expect(await screen.findByText("No questions yet")).toBeTruthy();
    expect(screen.queryByTestId("item-preview")).toBeNull();
  });

  it("says so when the source in the address does not exist", async () => {
    mocked.listSources.mockResolvedValue([source()]);
    nav.go("/admin/question-sources?source=synth-missing");
    render(<QuestionSourcesPage />);
    expect(await screen.findByText("This source does not exist")).toBeTruthy();
    expect(screen.getByText("Back to all sources")).toBeTruthy();
  });

  it("keeps the solution out of the page until an administrator expands it", async () => {
    mocked.listSources.mockResolvedValue([source()]);
    nav.go("/admin/question-sources?source=synth-a");
    render(<QuestionSourcesPage />);

    fireEvent.click(await screen.findByText("SYNTH stem 1.1"));
    await waitFor(() => expect(mocked.getItemPreview).toHaveBeenCalledWith("item-1"));
    expect(screen.queryByText("SYNTH-FINAL", { exact: false })).toBeNull();
    expect(screen.queryByTestId("solution")).toBeNull();

    fireEvent.click(await screen.findByText("Show solution"));
    const solution = await screen.findByTestId("solution");
    expect(solution.textContent).toContain("SYNTH-FINAL");
    expect(solution.textContent).toContain("SYNTH worked solution");
  });

  it("switches a source on at once", async () => {
    mocked.listSources.mockResolvedValue([source(), source({ source_id: "synth-b", name: "SYNTH source B" })]);
    mocked.setSourceEnabled.mockImplementation(async (id, enabled) => source({ source_id: id, enabled }));
    render(<QuestionSourcesPage />);
    const switches = await screen.findAllByRole("switch");

    fireEvent.click(switches[0]);
    await waitFor(() => expect(mocked.setSourceEnabled).toHaveBeenCalledWith("synth-a", true));

    fireEvent.click(switches[1]);
    await waitFor(() => expect(mocked.setSourceEnabled).toHaveBeenCalledWith("synth-b", true));
  });

  it("opens a newly registered source", async () => {
    mocked.listSources.mockResolvedValue([source()]);
    mocked.createSource.mockResolvedValue(source({ source_id: "synth-new", name: "SYNTH new" }));
    render(<QuestionSourcesPage />);
    fireEvent.click(await screen.findByText("Register source"));
    mocked.listSources.mockResolvedValue([source(), source({ source_id: "synth-new", name: "SYNTH new" })]);
    await fillNewSource("SYNTH new");
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() => expect(nav.get()).toBe("source=synth-new"));
    expect(await screen.findByRole("heading", { name: "SYNTH new" })).toBeTruthy();
  });
});

describe("source form dialog", () => {
  const renderDialog = (onSubmit = vi.fn()) => {
    render(<SourceFormDialog open source={null} busy={false} error="" onSubmit={onSubmit} onCancel={vi.fn()} />);
    return onSubmit;
  };
  const type = (name: string) =>
    fireEvent.change(screen.getByPlaceholderText("e.g. Linear Algebra, 4th ed. exercises"), { target: { value: name } });
  const openPicker = (index = 0) => fireEvent.click(screen.getAllByText("Choose a book")[index]);
  const pickBook = async (title: string) =>
    fireEvent.click(await within(await screen.findByTestId("book-picker-results")).findByText(title));
  const choose = (label: RegExp) => fireEvent.click(screen.getByLabelText(label));

  it("asks for the name, the book and where the answers are, in that order, then optional metadata", async () => {
    renderDialog();
    await act(async () => {});
    const text = screen.getByRole("dialog").textContent ?? "";
    expect(text.indexOf("Name")).toBeLessThan(text.indexOf("Book with the exercises"));
    expect(text.indexOf("Book with the exercises")).toBeLessThan(text.indexOf("Where are the answers?"));
    expect(text.indexOf("Where are the answers?")).toBeLessThan(text.indexOf("License"));
    expect(text.indexOf("Web address")).toBeLessThan(text.indexOf("License"));
    expect(screen.queryByLabelText("Kind")).toBeNull();
    expect(screen.queryByText(/Copyright information/)).toBeNull();
    // The web address and licence are optional metadata (enabling never checks them); attribution replaces the
    // default credit line.
    expect((screen.getByLabelText(/^Web address/) as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText(/^License/) as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Attribution") as HTMLInputElement).value).toBe("");
    expect(screen.queryByText(/Printed page 1/)).toBeNull();
    expect(screen.queryByText(/Chapter pages/)).toBeNull();
    expect(screen.getByText("Another book")).toBeTruthy();
    expect(screen.getByText("In this book")).toBeTruthy();
    expect(screen.getByText("No answers")).toBeTruthy();
    expect(screen.queryByText(/solutions manual|answers at the back/)).toBeNull();
    expect(screen.queryByText("The whole answer book is treated as answers.")).toBeNull();
    expect(screen.queryByText("Answer book")).toBeNull();
    expect(screen.queryByText("Use the PDF page numbers the reader shows.")).toBeNull();
    expect(screen.queryByText("These exercises are for practice only and do not count toward mastery.")).toBeNull();
  });

  it("sends the optional web address as metadata", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^No answers/);
    fireEvent.change(screen.getByLabelText(/^Web address/), { target: { value: "https://example.test/source" } });
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ url: "https://example.test/source" });
  });

  it("defaults to another book and needs that answer book before saving", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    expect((screen.getByLabelText("Another book") as HTMLInputElement).checked).toBe(true);
    const save = screen.getByText("Save") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    openPicker(0); // the answer book
    const results = within(await screen.findByTestId("book-picker-results"));
    // The question book is not offered again as its own answer book.
    expect(results.queryByText("SYNTH Algebra")).toBeNull();
    fireEvent.click(await results.findByText("SYNTH Algebra solutions"));
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      kind: "textbook",
      kb_name: "synth-kb",
      document_key: "synth-book-a.pdf",
      solution_kb_name: "synth-kb",
      solution_document_key: "synth-solutions.pdf",
      exercises_include_answers: false,
      answer_page_index_ranges: [],
    });
  });

  it("keeps the answer-book picker inside the dialog column", async () => {
    renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    // The answer book picker lives inside the 「Where are the answers?」 fieldset.
    openPicker(0);
    const picker = await screen.findByTestId("book-picker");
    const fieldset = screen.getByTestId("answer-place");
    expect(fieldset.contains(picker)).toBe(true);
    // A fieldset's default min-inline-size: min-content would let the picker grow
    // past the centred dialog; both ends of the chain can shrink instead.
    expect(fieldset.className).toContain("min-w-0");
    expect(picker.className).toContain("min-w-0");
    expect(picker.className).toContain("max-w-full");
    expect((picker.closest("form") as HTMLElement).className).toContain("min-w-0");
  });

  it("maps answers in this book onto the in-book flag and its PDF page ranges", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^In this book/);
    fireEvent.change(screen.getByLabelText("Answer range 1 first page"), { target: { value: "312" } });
    fireEvent.change(screen.getByLabelText("Answer range 1 last page"), { target: { value: "340" } });
    fireEvent.click(screen.getByText("Add another range"));
    fireEvent.change(screen.getByLabelText("Answer range 2 first page"), { target: { value: "400" } });
    fireEvent.change(screen.getByLabelText("Answer range 2 last page"), { target: { value: "401" } });
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      solution_kb_name: "",
      solution_document_key: "",
      exercises_include_answers: true,
      answer_page_index_ranges: [
        [311, 339],
        [399, 400],
      ],
    });
  });

  it("needs at least one answer page range when the answers are in this book", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^In this book/);
    const save = screen.getByText("Save") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect(screen.getByText("Enter at least one answer page range.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Answer range 1 first page"), { target: { value: "312" } });
    fireEvent.change(screen.getByLabelText("Answer range 1 last page"), { target: { value: "340" } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it("refuses a bad answer page inline and saves nothing", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^In this book/);
    fireEvent.change(screen.getByLabelText("Answer range 1 first page"), { target: { value: "40" } });
    fireEvent.change(screen.getByLabelText("Answer range 1 last page"), { target: { value: "12" } });
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText("The first page cannot come after the last.")).toBeTruthy();
  });

  it("saves no answers as neither an answer book nor in-book answers", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^No answers/);
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      solution_kb_name: "",
      solution_document_key: "",
      exercises_include_answers: false,
      answer_page_index_ranges: [],
    });
  });

  it("fills the name and edition from the chosen book until the administrator types", async () => {
    const onSubmit = renderDialog();
    const name = screen.getByPlaceholderText("e.g. Linear Algebra, 4th ed. exercises") as HTMLInputElement;
    expect(document.activeElement).toBe(name);
    openPicker();
    await pickBook("SYNTH Algebra");
    expect(name.value).toBe("SYNTH Algebra");
    expect(screen.getByTestId("chosen-book-meta").textContent).toBe("Edition 4 · synth-kb");
    type("SYNTH mine");
    fireEvent.click(screen.getAllByText("Change")[0]);
    await pickBook("SYNTH Algebra 学习指导");
    expect(name.value).toBe("SYNTH mine");
    choose(/^No answers/);
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({ name: "SYNTH mine", kind: "textbook" });
  });

  it("returns focus to the button that opened the picker", async () => {
    renderDialog();
    openPicker();
    await screen.findByTestId("book-picker");
    fireEvent.keyDown(within(screen.getByTestId("book-picker")).getByRole("combobox"), { key: "Escape" });
    expect(document.activeElement?.textContent).toBe("Choose a book");
    openPicker();
    await pickBook("SYNTH Algebra");
    await waitFor(() => expect(document.activeElement?.textContent).toBe("Change"));
  });

  it("clears an answer book that becomes the question book", async () => {
    renderDialog();
    openPicker(0);
    await pickBook("SYNTH Algebra");
    openPicker(0);
    await pickBook("SYNTH Algebra solutions");
    fireEvent.click(screen.getAllByText("Change")[0]);
    await pickBook("SYNTH Algebra solutions");
    expect((screen.getByText("Save") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getAllByText("Choose a book")).toHaveLength(1);
  });

  it("opens an existing source on the answer place it stores", async () => {
    const sources: [Partial<QuestionSource>, RegExp][] = [
      [{ kb_name: "synth-kb", document_key: "synth-book-a.pdf", solution_kb_name: "synth-kb", solution_document_key: "synth-solutions.pdf" }, /^Another book/],
      [{ kb_name: "synth-kb", document_key: "synth-book-a.pdf", exercises_include_answers: true, answer_page_index_ranges: [[311, 339]] }, /^In this book/],
      [{ kb_name: "synth-kb", document_key: "synth-book-a.pdf" }, /^No answers/],
    ];
    for (const [over, label] of sources) {
      const { unmount } = render(
        <SourceFormDialog open source={source(over)} busy={false} error="" onSubmit={vi.fn()} onCancel={vi.fn()} />,
      );
      await act(async () => {});
      expect((screen.getByLabelText(label) as HTMLInputElement).checked).toBe(true);
      unmount();
    }
  });

  it("re-registers a source of a removed kind from a chosen book", async () => {
    const onSubmit = vi.fn();
    render(
      <SourceFormDialog
        open
        source={source({ kind: "open_bank" as QuestionSource["kind"] })}
        busy={false}
        error=""
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />,
    );
    await act(async () => {});
    // The removed kind cannot be sent back (the API answers 409), so the form asks for the book instead.
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^No answers/);
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      kind: "textbook",
      kb_name: "synth-kb",
      document_key: "synth-book-a.pdf",
    });
  });

  it("does not re-register a removed kind from a name-only save", async () => {
    const onSubmit = vi.fn();
    render(
      <SourceFormDialog
        open
        source={source({
          kind: "open_bank" as QuestionSource["kind"],
          kb_name: "synth-kb",
          document_key: "synth-book-a.pdf",
        })}
        busy={false}
        error=""
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />,
    );
    await act(async () => {});
    fireEvent.change(screen.getByLabelText(/^Name/), { target: { value: "SYNTH renamed" } });
    // Even with a stored book, the admin must choose one: the old kind itself cannot be sent back.
    expect((screen.getByText("Save") as HTMLButtonElement).disabled).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("re-registers a removed kind when the same stored book is chosen again", async () => {
    const onSubmit = vi.fn();
    render(
      <SourceFormDialog
        open
        source={source({
          kind: "open_bank" as QuestionSource["kind"],
          kb_name: "synth-kb",
          document_key: "synth-book-a.pdf",
        })}
        busy={false}
        error=""
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />,
    );
    await act(async () => {});
    // A name-only save stays refused: only re-choosing the book confirms the kind change.
    expect((screen.getByText("Save") as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByText("Change"));
    await pickBook("SYNTH Algebra");
    expect((screen.getByText("Save") as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      kind: "textbook",
      kb_name: "synth-kb",
      document_key: "synth-book-a.pdf",
    });
  });

  it("keeps a stored web address, licence, attribution and page offset when an old source is saved", async () => {
    const onSubmit = vi.fn();
    render(
      <SourceFormDialog
        open
        source={source({
          kb_name: "synth-kb",
          document_key: "synth-book-a.pdf",
          url: "https://example.test/stored",
          license: "SYNTH-LICENCE",
          attribution: "SYNTH authors",
          printed_page_one_index: 9,
        })}
        busy={false}
        error=""
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />,
    );
    await act(async () => {});
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      url: "https://example.test/stored",
      license: "SYNTH-LICENCE",
      attribution: "SYNTH authors",
      printed_page_one_index: 9,
    });
  });

  it("sets the display mode in the form", async () => {
    const onSubmit = renderDialog();
    openPicker();
    await pickBook("SYNTH Algebra");
    choose(/^No answers/);
    fireEvent.change(screen.getByLabelText(/^Display mode/), { target: { value: "bilingual" } });
    fireEvent.click(screen.getByText("Save"));
    expect(onSubmit.mock.calls[0][0].display_mode).toBe("bilingual");
  });
});

type Deferred<T> = { promise: Promise<T>; resolve: (v: T) => void; reject: (e: unknown) => void };
function deferred<T>(): Deferred<T> {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}
const detailFor = (n: number) => ({
  item: { ...item, item_id: `item-${n}`, number_label: `1.${n}`, stem: `SYNTH stem 1.${n}` },
  solutions: [
    { origin: "official", solution_ref: "", text: `SYNTH solution ${n}`, final_answer: `SYNTH-FINAL-${n}`, accepted_answers: [], verification_status: "verified" as const, method: "", report: "" },
  ],
});

async function openPreview() {
  mocked.listSources.mockResolvedValue([source()]);
  mocked.listSourceItems.mockResolvedValue({
    items: [
      { ...item, item_id: "item-1", number_label: "1.1", stem: "SYNTH stem 1.1" },
      { ...item, item_id: "item-2", number_label: "1.2", stem: "SYNTH stem 1.2" },
    ],
    total: 2,
    limit: 10,
    offset: 0,
  });
  nav.go("/admin/question-sources?source=synth-a");
  render(<QuestionSourcesPage />);
  await screen.findByText("SYNTH stem 1.2");
}

describe("item preview robustness", () => {
  it("ignores a slow answer for an item that is no longer open", async () => {
    await openPreview();
    const first = deferred<ReturnType<typeof detailFor>>();
    mocked.getItemPreview.mockImplementation((id: string) =>
      id === "item-1" ? first.promise : Promise.resolve(detailFor(2)),
    );
    fireEvent.click(screen.getByText("SYNTH stem 1.1"));
    fireEvent.click(screen.getByText("SYNTH stem 1.2"));
    const showButton = (await screen.findByText("Show solution")).closest("button") as HTMLButtonElement;
    await waitFor(() => expect(showButton.disabled).toBe(false));
    fireEvent.click(showButton);
    await act(async () => {
      first.resolve(detailFor(1));
    });
    const solution = await screen.findByTestId("solution");
    expect(solution.textContent).toContain("SYNTH-FINAL-2");
    expect(solution.textContent).not.toContain("SYNTH-FINAL-1");
  });

  it("shows a per-item error and clears it after a later successful open", async () => {
    await openPreview();
    mocked.getItemPreview.mockRejectedValueOnce(new Error("SYNTH boom"));
    fireEvent.click(screen.getByText("SYNTH stem 1.1"));
    expect((await screen.findByText("SYNTH boom"))).toBeTruthy();
    mocked.getItemPreview.mockResolvedValueOnce(detailFor(2));
    fireEvent.click(screen.getByText("SYNTH stem 1.2"));
    await waitFor(() => expect(screen.queryByText("SYNTH boom")).toBeNull());
  });

  it("applies only the latest item list when the chapter changes quickly", async () => {
    await openPreview();
    const slow = deferred<{ items: PreviewItem[]; total: number; limit: number; offset: number }>();
    mocked.listSourceItems.mockReset();
    mocked.listSourceItems
      .mockImplementationOnce(() => slow.promise)
      .mockResolvedValueOnce({ items: [{ ...item, item_id: "item-9", number_label: "9.9", stem: "SYNTH latest" }], total: 1, limit: 10, offset: 0 });
    await screen.findByRole("option", { name: "SYNTH chapter 1" });
    const select = screen.getByLabelText("Chapter");
    fireEvent.change(select, { target: { value: "ch01" } });
    fireEvent.change(select, { target: { value: (select as HTMLSelectElement).options[0].value } });
    await screen.findByText("SYNTH latest");
    await act(async () => {
      slow.resolve({ items: [{ ...item, item_id: "item-8", number_label: "8.8", stem: "SYNTH stale" }], total: 1, limit: 10, offset: 0 });
    });
    expect(screen.queryByText("SYNTH stale")).toBeNull();
    expect(screen.getByText("SYNTH latest")).toBeTruthy();
  });

  it("can filter to items that have no chapter", async () => {
    mocked.getSourceStats.mockResolvedValue({ ...stats, chapters: [{ chapter_key: "", chapter_label: "", count: 1 }, ...stats.chapters] });
    await openPreview();
    await screen.findByRole("option", { name: "(no chapter)" });
    mocked.listSourceItems.mockClear();
    fireEvent.change(screen.getByLabelText("Chapter"), { target: { value: "::none" } });
    await waitFor(() => expect(mocked.listSourceItems).toHaveBeenCalled());
    expect(mocked.listSourceItems.mock.calls[0][1]).toMatchObject({ chapterKey: "" });
  });
});

describe("page resilience", () => {
  it("does not carry an error from the list into a source's detail", async () => {
    mocked.listSources.mockResolvedValue([source()]);
    mocked.setSourceEnabled.mockRejectedValue(new Error("SYNTH toggle failed"));
    render(<QuestionSourcesPage />);
    fireEvent.click((await screen.findAllByRole("switch"))[0]);
    expect(await screen.findByText("SYNTH toggle failed")).toBeTruthy();
    fireEvent.click(screen.getByText("SYNTH source A"));
    await screen.findByTestId("source-detail");
    expect(screen.queryByText("SYNTH toggle failed")).toBeNull();
    act(() => nav.go("/admin/question-sources?source=synth-missing"));
    expect(await screen.findByText("This source does not exist")).toBeTruthy();
  });

  it("opens a new source even when reloading the list fails", async () => {
    mocked.listSources.mockResolvedValueOnce([source()]).mockRejectedValue(new Error("SYNTH reload failed"));
    mocked.createSource.mockResolvedValue(source({ source_id: "synth-new", name: "SYNTH new", item_count: 0 }));
    render(<QuestionSourcesPage />);
    fireEvent.click(await screen.findByText("Register source"));
    await fillNewSource("SYNTH new");
    fireEvent.click(screen.getByText("Save"));
    expect(await screen.findByRole("heading", { name: "SYNTH new" })).toBeTruthy();
    expect(screen.queryByText("This source does not exist")).toBeNull();
  });

  it("offers a retry when the list fails to load", async () => {
    mocked.listSources.mockRejectedValueOnce(new Error("SYNTH list down")).mockResolvedValue([source()]);
    render(<QuestionSourcesPage />);
    expect(await screen.findByText("SYNTH list down")).toBeTruthy();
    expect(screen.queryByTestId("empty-state")).toBeNull();
    fireEvent.click(screen.getByText("Retry"));
    expect(await screen.findByTestId("source-list")).toBeTruthy();
    expect(screen.queryByText("SYNTH list down")).toBeNull();
  });

  it("offers a retry when a source's numbers fail to load", async () => {
    mocked.listSources.mockResolvedValue([source()]);
    mocked.getSourceStats.mockRejectedValueOnce(new Error("SYNTH stats down"));
    nav.go("/admin/question-sources?source=synth-a");
    render(<QuestionSourcesPage />);
    expect(await screen.findByText("SYNTH stats down")).toBeTruthy();
    fireEvent.click(screen.getByText("Retry"));
    expect(await screen.findByTestId("source-stats")).toBeTruthy();
  });

  it("shows an error instead of an endless skeleton when the auth check rejects", async () => {
    authStatus.fn = async () => {
      throw new Error("SYNTH auth down");
    };
    mocked.listSources.mockResolvedValue([]);
    render(<QuestionSourcesPage />);
    expect(await screen.findByText("SYNTH auth down")).toBeTruthy();
  });

  it("opens the editor on the answer pages when the 待核对 badge is clicked", async () => {
    // Answer pages the importer detected with low confidence are what the badge is for.
    mocked.listSources.mockResolvedValue([
      source({
        kb_name: "synth-kb",
        document_key: "synth-book-a.pdf",
        exercises_include_answers: true,
        answer_page_index_ranges: [[311, 339]],
        answer_page_origin: "auto",
        answer_page_confidence: 0.4,
      }),
    ]);
    render(<QuestionSourcesPage />);
    fireEvent.click(await screen.findByRole("button", { name: /Needs review/ }));
    expect((await screen.findByLabelText("Answer range 1 first page") as HTMLInputElement).value).toBe("312");
  });

  it("keeps the dialog open on backdrop click or Escape after typing, and closes it when pristine", async () => {
    const onCancel = vi.fn();
    render(<SourceFormDialog open source={null} busy={false} error="" onSubmit={vi.fn()} onCancel={onCancel} />);
    await act(async () => {});
    const backdrop = screen.getByRole("dialog");
    fireEvent.click(backdrop);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(2);
    fireEvent.change(screen.getByPlaceholderText("e.g. Linear Algebra, 4th ed. exercises"), { target: { value: "SYNTH typed" } });
    fireEvent.click(backdrop);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onCancel).toHaveBeenCalledTimes(2);
  });

  it("shows authors from listLibraryBooks in the book picker without falling back to kb_name", async () => {
    mocked.listLibraryBooks.mockResolvedValue([
      {
        kb_name: "synth-kb-1",
        document_key: "alg-1.pdf",
        title: "SYNTH Algebra",
        edition: "4",
        authors: ["Alice Smith", "Bob Jones", "Carol Lee"],
        authors_et_al: false,
      },
      {
        kb_name: "synth-kb-2",
        document_key: "alg-2.pdf",
        title: "SYNTH Algebra",
        edition: "4",
        authors: [],
        authors_et_al: false,
      },
    ]);
    render(<SourceFormDialog open source={null} busy={false} error="" onSubmit={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.click(screen.getAllByText("Choose a book")[0]);
    const results = await screen.findByTestId("book-picker-results");
    expect(await within(results).findByText(/Alice Smith, Bob Jones et al\./)).toBeTruthy();
    expect(within(results).queryByText(/synth-kb-2/)).toBeNull();
  });
});
