// MIT-licensed project file (not derived from DeepTutor sources).
// Question source page errors and recovery actions.

import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { nav } from "@/tests/helpers/question-sources-navigation";
import QuestionSourcesPage from "@/app/(admin)/admin/question-sources/page";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SourceFormDialog } from "@/features/question-sources/components/SourceFormDialog";
import * as auth from "@/lib/auth";
import { jsonResponse, source, stats, handlers, renderQuestionSourcesPage, fillNewSource, cleanupQuestionSources, resetQuestionSources } from "@/tests/helpers/question-sources";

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

const renderPage = () => renderQuestionSourcesPage(QuestionSourcesPage);

describe("page resilience", () => {
  it("does not carry an error from the list into a source's detail", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
    handlers.setEnabled.mockImplementation(() => jsonResponse({ detail: "SYNTH toggle failed" }, 500));
    renderPage();
    fireEvent.click((await screen.findAllByRole("switch"))[0]);
    expect(await screen.findByText("SYNTH toggle failed")).toBeTruthy();
    fireEvent.click(screen.getByText("SYNTH source A"));
    await screen.findByTestId("source-detail");
    expect(screen.queryByText("SYNTH toggle failed")).toBeNull();
    act(() => nav.go("/admin/question-sources?source=synth-missing"));
    expect(await screen.findByText("This source does not exist")).toBeTruthy();
  });

  it("opens a new source even when reloading the list fails", async () => {
    handlers.listSources
      .mockImplementationOnce(() => jsonResponse({ sources: [source()] }))
      .mockImplementation(() => jsonResponse({ detail: "SYNTH reload failed" }, 500));
    handlers.createSource.mockImplementation(() =>
      jsonResponse({ source: source({ source_id: "synth-new", name: "SYNTH new", item_count: 0 }) }),
    );
    renderPage();
    fireEvent.click(await screen.findByText("Register source"));
    await fillNewSource("SYNTH new");
    fireEvent.click(screen.getByText("Save"));
    expect(await screen.findByRole("heading", { name: "SYNTH new" })).toBeTruthy();
    expect(screen.queryByText("This source does not exist")).toBeNull();
  });

  it("offers a retry when the list fails to load", async () => {
    handlers.listSources
      .mockImplementationOnce(() => jsonResponse({ detail: "SYNTH list down" }, 500))
      .mockImplementation(() => jsonResponse({ sources: [source()] }));
    renderPage();
    expect(await screen.findByText("SYNTH list down")).toBeTruthy();
    expect(screen.queryByTestId("empty-state")).toBeNull();
    fireEvent.click(screen.getByText("Retry"));
    expect(await screen.findByTestId("source-list")).toBeTruthy();
    expect(screen.queryByText("SYNTH list down")).toBeNull();
  });

  it("offers a retry when a source's numbers fail to load", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
    handlers.getStats
      .mockImplementationOnce(() => jsonResponse({ detail: "SYNTH stats down" }, 500))
      .mockImplementation(() => jsonResponse(stats));
    nav.go("/admin/question-sources?source=synth-a");
    renderPage();
    expect(await screen.findByText("SYNTH stats down")).toBeTruthy();
    fireEvent.click(screen.getByText("Retry"));
    expect(await screen.findByTestId("source-stats")).toBeTruthy();
  });

  it("shows an error instead of an endless skeleton when the auth check rejects", async () => {
    vi.spyOn(auth, "fetchAuthStatus").mockRejectedValueOnce(new Error("SYNTH auth down"));
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [] }));
    renderPage();
    expect(await screen.findByText("SYNTH auth down")).toBeTruthy();
  });

  it("opens the editor on the answer pages when the 待核对 badge is clicked", async () => {
    // Answer pages the importer detected with low confidence are what the badge is for.
    handlers.listSources.mockImplementation(() =>
      jsonResponse({
        sources: [
          source({
            kb_name: "synth-kb",
            document_key: "synth-book-a.pdf",
            exercises_include_answers: true,
            answer_page_index_ranges: [[311, 339]],
            answer_page_origin: "auto",
            answer_page_confidence: 0.4,
          }),
        ],
      }),
    );
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /Needs review/ }));
    expect(((await screen.findByLabelText("Answer range 1 first page")) as HTMLInputElement).value).toBe("312");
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
    handlers.books = [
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
    ];
    render(<SourceFormDialog open source={null} busy={false} error="" onSubmit={vi.fn()} onCancel={vi.fn()} />);
    fireEvent.click(screen.getAllByText("Choose a book")[0]);
    const results = await screen.findByTestId("book-picker-results");
    expect(await within(results).findByText(/Alice Smith, Bob Jones et al\./)).toBeTruthy();
    expect(within(results).queryByText(/synth-kb-2/)).toBeNull();
  });
});
