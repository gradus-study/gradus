// Modified by the Gradus project, 2026.
import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import SpaceQuestionsPage from "@/app/(utility)/space/questions/page";
import PracticeRoutePage from "@/app/(workspace)/learning/practice/page";
import { initI18n } from "@/i18n/init";
import { readPracticeCount, savePracticeCount } from "@/lib/practice-count";
import * as api from "@/lib/practice-api";
import * as notebook from "@/lib/notebook-api";

const replace = vi.fn();
vi.mock("next/navigation", () => ({
  usePathname: () => "/learning/practice",
  useSearchParams: () => new URLSearchParams("workspace=work-a&view=mistakes"),
  useRouter: () => ({ replace }),
}));
// The question bank is real; only its HTTP client answers from here, with
// eight stored mistakes (and a different list for the whole bank).
vi.mock("@/lib/notebook-api", async original => ({
  ...(await original<typeof import("@/lib/notebook-api")>()),
  listNotebookEntries: vi.fn(),
  listCategories: vi.fn(),
  getQuestionBankStats: vi.fn(),
  listQuestionBankMaterials: vi.fn(),
}));
vi.mock("@/lib/practice-api", async original => ({
  ...(await original<typeof api>()),
  getPracticeSummary: vi.fn(),
  getPracticeQuestion: vi.fn(),
  getPracticeAnalytics: vi.fn(),
}));
initI18n("en");

function storedEntry(id: number, question: string) {
  return {
    id, session_id: "lesson", session_title: "Lesson", turn_id: "", question_id: `q${id}`,
    question, question_type: "short_answer", options: {}, correct_answer: "", explanation: "",
    difficulty: "", user_answer: "", source: "deep_question", material_id: "", material_title: "",
    section_id: "", section_title: "", score_trend: "new", is_correct: false, resolved: false,
    bookmarked: false, followup_session_id: "", created_at: id, updated_at: id,
  } as notebook.NotebookEntry;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(notebook.listNotebookEntries).mockImplementation(async filter => {
    const items = filter?.mistakes_only
      ? Array.from({ length: 8 }, (_, index) => storedEntry(index + 1, `Stored mistake ${index + 1}`))
      : [storedEntry(100, "Stored question")];
    return { items, total: items.length };
  });
  vi.mocked(notebook.listCategories).mockResolvedValue([]);
  vi.mocked(notebook.getQuestionBankStats).mockResolvedValue({
    total: 67, wrong: 42, unresolved: 42, bookmarked: 0, uncategorized: 67,
  });
  vi.mocked(notebook.listQuestionBankMaterials).mockResolvedValue([]);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    }
  );
  vi.mocked(api.getPracticeSummary).mockResolvedValue({
    total: 67,
    mistakes: 42,
    due: 38,
    overdue: 38,
    reviewed_today: 4,
    next_due_at: null,
    day_end: 100,
    timezone: "UTC",
  });
  vi.mocked(api.getPracticeAnalytics).mockResolvedValue({
    timezone: "UTC",
    days: 30,
    start_date: "2026-09-19",
    end_date: "2026-09-19",
    updated_at: 100,
    totals: { questions: 2, mistakes: 1, reviews: 4 },
    daily: [{ date: "2026-09-19", questions: 2, mistakes: 1, reviews: 4 }],
    sources: [],
  });
});

/** Practise the stored mistakes on screen, once the bank has loaded them. */
async function practiceThisPage() {
  await screen.findByText("Stored mistake 8");
  fireEvent.click(screen.getByRole("button", { name: "Practice this page" }));
}

it("keeps Learning Space in its own collection route with imports and no daily review panels", async () => {
  render(<SpaceQuestionsPage />);
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Question Bank");
  expect(await screen.findByRole("tab", { name: "Mistakes42" })).toHaveAttribute(
    "aria-selected",
    "true"
  );
  expect(await screen.findByText("Stored mistake 1")).toBeVisible();
  expect(screen.queryByText("Stored question")).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Practice activity" })).not.toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Today's review" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Practice this page" })).toBeVisible();
  expect(api.getPracticeAnalytics).not.toHaveBeenCalled();
  expect(api.getPracticeSummary).toHaveBeenCalledWith();

  fireEvent.click(screen.getByRole("button", { name: "Import questions" }));
  expect(screen.getByRole("combobox", { name: "Import into" })).toHaveValue("mistakes");
  expect(screen.getByLabelText(/Choose a question file/)).toBeVisible();
  fireEvent.click(screen.getByRole("tab", { name: "Question Bank67" }));
  expect(replace).toHaveBeenLastCalledWith(
    "/space/questions?workspace=work-a&view=bank",
    { scroll: false }
  );
});

it("opens daily review in Personalized Learning", async () => {
  render(<PracticeRoutePage />);
  expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("Practice");
  expect(await screen.findByRole("region", { name: "Today's review" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Start today's review" })).toBeEnabled();
  expect(api.getPracticeSummary).toHaveBeenCalledWith();
});


it("asks for a question count (default 5) before manual practice and returns to the same mistakes view", async () => {
  vi.mocked(api.getPracticeQuestion).mockResolvedValue({
    entry: {
      id: 1, session_id: "lesson", session_title: "Lesson", turn_id: "", question_id: "q1",
      question: "Which ocean?", question_type: "single_choice", options: { A: "Pacific", B: "Atlantic" },
      correct_answer: "B", explanation: "Reference explanation", difficulty: "", user_answer: "",
      source: "deep_question", material_id: "", material_title: "", section_id: "", section_title: "",
      score_trend: "new", is_correct: false, resolved: false, bookmarked: false, followup_session_id: "", created_at: 1, updated_at: 1,
    },
    state: { version: 2, review_count: 1, is_mistake: true, due_at: 100 },
  });
  render(<SpaceQuestionsPage />);
  await screen.findByRole("tab", { name: "Mistakes42" });
  await practiceThisPage();
  const dialog = await screen.findByRole("dialog", { name: "Practice" });
  expect(within(dialog).getByRole("radio", { name: "5" })).toHaveAttribute("aria-checked", "true");
  expect(within(dialog).getByLabelText("Number of questions")).toHaveValue(5);
  fireEvent.click(within(dialog).getByRole("button", { name: "Start practice" }));
  expect(await screen.findByRole("button", { name: "Back to library" })).toBeVisible();
  expect(screen.getByText("5 remaining")).toBeVisible();
  expect(api.getPracticeQuestion).toHaveBeenCalledWith(1, undefined);
  expect(screen.queryByText("Stored mistake 1")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Back to library" }));
  expect(await screen.findByText("Stored mistake 1")).toBeVisible();
  expect(screen.getByRole("tab", { name: "Mistakes42" })).toHaveAttribute("aria-selected", "true");
  expect(replace).not.toHaveBeenCalled();
  expect(api.getPracticeSummary).toHaveBeenLastCalledWith();
});

it("remembers the free-practice count and uses it for the next set", async () => {
  vi.mocked(api.getPracticeQuestion).mockResolvedValue({
    entry: {
      id: 1, session_id: "lesson", session_title: "Lesson", turn_id: "", question_id: "q1",
      question: "Which ocean?", question_type: "single_choice", options: { A: "Pacific", B: "Atlantic" },
      correct_answer: "B", explanation: "Reference explanation", difficulty: "", user_answer: "",
      source: "deep_question", material_id: "", material_title: "", section_id: "", section_title: "",
      score_trend: "new", is_correct: false, resolved: false, bookmarked: false, followup_session_id: null, created_at: 1, updated_at: 1,
    },
    state: { version: 2, review_count: 1, is_mistake: true, due_at: 100 },
  });
  savePracticeCount("free", 3);
  render(<SpaceQuestionsPage />);
  await screen.findByRole("tab", { name: "Mistakes42" });
  await practiceThisPage();
  const dialog = await screen.findByRole("dialog", { name: "Practice" });
  expect(within(dialog).getByLabelText("Number of questions")).toHaveValue(3);
  fireEvent.change(within(dialog).getByLabelText("Number of questions"), { target: { value: "7" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Start practice" }));
  expect(await screen.findByRole("button", { name: "Back to library" })).toBeVisible();
  expect(screen.getByText("7 remaining")).toBeVisible();
  expect(readPracticeCount("free")).toBe(7);
  expect(readPracticeCount("chapter")).toBe(5);
});

it("caps the free-practice count at the selected questions and shows availability", async () => {
  vi.mocked(api.getPracticeQuestion).mockImplementation(async (id: number) => ({
    entry: {
      id, session_id: "lesson", session_title: "Lesson", turn_id: "", question_id: `q${id}`,
      question: "Which ocean?", question_type: "single_choice", options: { A: "Pacific", B: "Atlantic" },
      correct_answer: "B", explanation: "", difficulty: "", user_answer: "",
      source: "deep_question", material_id: "", material_title: "", section_id: "", section_title: "",
      score_trend: "new", is_correct: false, resolved: false, bookmarked: false, followup_session_id: "", created_at: 1, updated_at: 1,
    },
    state: { version: 1, review_count: 0, is_mistake: false, due_at: 100 },
  }));
  render(<SpaceQuestionsPage />);
  await screen.findByRole("tab", { name: "Mistakes42" });
  // The stored mistakes are exactly eight questions.
  await practiceThisPage();
  const dialog = await screen.findByRole("dialog", { name: "Practice" });
  expect(within(dialog).getByText("8 questions available.")).toBeVisible();
  expect(within(dialog).getByRole("radio", { name: "5" })).toHaveAttribute("aria-checked", "true");
  for (const preset of ["10", "15", "20"]) {
    expect(within(dialog).getByRole("radio", { name: preset })).toHaveAttribute("aria-disabled", "true");
  }
  const input = within(dialog).getByLabelText("Number of questions");
  expect(input).toHaveAttribute("max", "8");
  fireEvent.change(input, { target: { value: "12" } });
  fireEvent.blur(input);
  expect(input).toHaveValue(8);
  fireEvent.click(within(dialog).getByRole("button", { name: "Start practice" }));
  expect(await screen.findByText("8 remaining")).toBeVisible();
  expect(readPracticeCount("free")).toBe(8);
});
