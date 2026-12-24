// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { initI18n } from "@/i18n/init";
import { SourceFormDialog } from "@/features/question-sources/components/SourceFormDialog";
import { SourceList } from "@/features/question-sources/components/SourceList";
import type { QuestionSource } from "@/lib/question-sources-api";

initI18n("en");

const api = vi.hoisted(() => ({
  listLibraryBooks: vi.fn(),
  getSourceStats: vi.fn(),
}));

vi.mock("next/link", () => ({
  default: ({ children, href, ...props }: { children: React.ReactNode; href: string; [key: string]: unknown }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

vi.mock("@/lib/question-sources-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/question-sources-api")>();
  return {
    ...actual,
    listLibraryBooks: api.listLibraryBooks,
    getSourceStats: api.getSourceStats,
  };
});

// Synthetic data only: every name says SYNTH.
const BOOKS = [
  {
    kb_name: "synth-kb",
    document_key: "synth-book.pdf",
    title: "SYNTH Control Theory",
    edition: "4",
    page_count: 400,
  },
  {
    kb_name: "synth-kb",
    document_key: "synth-other.pdf",
    title: "SYNTH Algebra",
    edition: "",
    page_count: 300,
  },
];

const source = (over: Partial<QuestionSource> = {}): QuestionSource => ({
  source_id: "synth-a",
  name: "SYNTH source",
  kind: "textbook",
  subject: "",
  kb_name: "synth-kb",
  document_key: "synth-book.pdf",
  edition: "4",
  url: "",
  license: "",
  attribution: "",
  display_mode: "original",
  enabled: true,
  import_status: "",
  item_count: 86,
  active_count: 86,
  answer_page_index_ranges: [[311, 339]],
  answer_page_origin: "manual",
  answer_page_confidence: null,
  printed_page_one_index: 9,
  chapter_page_ranges: [],
  chapter_count: 0,
  ...over,
});

beforeEach(() => {
  api.listLibraryBooks.mockResolvedValue(BOOKS);
  api.getSourceStats.mockResolvedValue({ chapters: [] });
});

const renderDialog = async (
  props: Partial<Parameters<typeof SourceFormDialog>[0]> = {},
): Promise<{ onSubmit: ReturnType<typeof vi.fn> }> => {
  const onSubmit = vi.fn();
  render(
    <SourceFormDialog
      open
      source={source()}
      busy={false}
      error=""
      onSubmit={onSubmit}
      onCancel={() => {}}
      {...props}
    />,
  );
  // The book list and the chapter catalog arrive after the first paint; flush them inside act.
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
  return { onSubmit };
};

describe("question source answer pages", () => {
  it("shows the stored answer pages as 1-based PDF pages and sends 0-based indexes", async () => {
    const { onSubmit } = await renderDialog();
    expect((screen.getByLabelText(/^In this book/) as HTMLInputElement).checked).toBe(true);
    // Three hundred eleven in the bank is page 312 to a reader.
    expect((screen.getByLabelText("Answer range 1 first page") as HTMLInputElement).value).toBe("312");
    expect((screen.getByLabelText("Answer range 1 last page") as HTMLInputElement).value).toBe("340");
    fireEvent.change(screen.getByLabelText("Answer range 1 first page"), { target: { value: "300" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      exercises_include_answers: true,
      answer_page_index_ranges: [[299, 339]],
    });
  });

  it("shows no printed-page offset and no chapter page numbers", async () => {
    await renderDialog();
    expect(screen.queryByText(/printed p\./)).toBeNull();
    expect(screen.queryByLabelText("PDF page of printed page 1")).toBeNull();
    expect(screen.queryByText(/Chapter pages/)).toBeNull();
  });

  it("reports overlapping answer ranges instead of merging them", async () => {
    const { onSubmit } = await renderDialog();
    fireEvent.click(screen.getByText("Add another range"));
    fireEvent.change(screen.getByLabelText("Answer range 2 first page"), { target: { value: "330" } });
    fireEvent.change(screen.getByLabelText("Answer range 2 last page"), { target: { value: "350" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText("Overlaps with range 1.")).toBeInTheDocument();
  });

  it("refuses a page past the end of the book", async () => {
    const { onSubmit } = await renderDialog();
    fireEvent.change(screen.getByLabelText("Answer range 1 last page"), { target: { value: "401" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText("This book has 400 pages.")).toBeInTheDocument();
  });

  it("turns a detected range into a hand-entered one as soon as it is edited", async () => {
    await renderDialog({ source: source({ answer_page_origin: "auto", answer_page_confidence: 0.5 }) });
    expect(screen.getByText("Auto-detected")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Answer range 1 first page"), { target: { value: "310" } });
    expect(screen.getByText("Entered by hand")).toBeInTheDocument();
    expect(screen.queryByText("Auto-detected")).toBeNull();
  });

  it("asks before a new book clears the answer pages, then clears them", async () => {
    await renderDialog();
    fireEvent.click(await screen.findByRole("button", { name: "Change" }));
    fireEvent.click(await screen.findByText("SYNTH Algebra"));
    expect(await screen.findByText("The answer pages you entered will be cleared.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Change and clear" }));
    await waitFor(() =>
      expect((screen.getByLabelText("Answer range 1 first page") as HTMLInputElement).value).toBe(""),
    );
    expect(screen.getByText("SYNTH Algebra")).toBeInTheDocument();
  });

  it("lets Escape answer the book-change question without closing the editor", async () => {
    const onCancel = vi.fn();
    await renderDialog({ onCancel });
    fireEvent.click(await screen.findByRole("button", { name: "Change" }));
    fireEvent.click(await screen.findByText("SYNTH Algebra"));
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(onCancel).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog", { name: "Edit question source" })).toBeInTheDocument();
    expect((screen.getByLabelText("Answer range 1 first page") as HTMLInputElement).value).toBe("312");
  });

  it("drops the answer pages when the answers move to another book", async () => {
    const { onSubmit } = await renderDialog();
    fireEvent.click(screen.getByLabelText(/^No answers/));
    expect(screen.queryByLabelText("Answer range 1 first page")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      exercises_include_answers: false,
      answer_page_index_ranges: [],
      solution_document_key: "",
    });
  });

  it("marks a source whose detected answer pages are uncertain, and opens them", async () => {
    const onCheck = vi.fn();
    render(
      <SourceList
        sources={[
          source({ source_id: "ok" }),
          source({ source_id: "unsure", name: "SYNTH unsure", answer_page_origin: "auto", answer_page_confidence: 0.4 }),
        ]}
        busyId={null}
        onToggleEnabled={() => {}}
        onCheckRanges={onCheck}
      />,
    );
    const badges = screen.getAllByRole("button", { name: /Needs review/ });
    expect(badges).toHaveLength(1);
    fireEvent.click(badges[0]);
    expect(onCheck.mock.calls[0][0].source_id).toBe("unsure");
  });
});
