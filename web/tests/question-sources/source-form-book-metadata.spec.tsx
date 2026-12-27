// MIT-licensed project file (not derived from DeepTutor sources).
// Question source book selection and saved metadata.

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SourceFormDialog } from "@/features/question-sources/components/SourceFormDialog";
import type { QuestionSource } from "@/lib/question-sources-api";
import { source, cleanupQuestionSources, resetQuestionSources } from "@/tests/helpers/question-sources";
import { renderSourceDialog as renderDialog, openBookPicker as openPicker, pickSourceBook as pickBook, chooseAnswerMode as choose } from "@/tests/helpers/question-sources-dialog";

vi.mock("next/navigation", async () => {
  const { nav } = await import("@/tests/helpers/question-sources-navigation");
  const { useSyncExternalStore } = await import("react");
  return {
    // Stable like Next's router, so effects keyed on it run once.
    useRouter: () => nav.router,
    useSearchParams: () => new URLSearchParams(useSyncExternalStore(nav.subscribe, nav.get)),
  };
});

beforeEach(resetQuestionSources);
afterEach(cleanupQuestionSources);

describe("source form dialog", () => {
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
