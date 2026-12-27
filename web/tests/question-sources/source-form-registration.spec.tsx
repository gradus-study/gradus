// MIT-licensed project file (not derived from DeepTutor sources).
// Question source form validation and registration.

import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { source, cleanupQuestionSources, resetQuestionSources } from "@/tests/helpers/question-sources";
import { renderSourceDialog as renderDialog, openBookPicker as openPicker, pickSourceBook as pickBook, chooseAnswerMode as choose, typeSourceName as type } from "@/tests/helpers/question-sources-dialog";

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
});
