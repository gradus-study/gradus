// MIT-licensed project file (not derived from DeepTutor sources).
// Question source list, details, and activation.

import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { nav } from "@/tests/helpers/question-sources-navigation";
import QuestionSourcesPage from "@/app/(admin)/admin/question-sources/page";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { jsonResponse, source, stats, item, handlers, renderQuestionSourcesPage, fillNewSource, cleanupQuestionSources, resetQuestionSources } from "@/tests/helpers/question-sources";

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

describe("question sources page", () => {
  it("leads an empty page to registering the first source, with no unavailable entries", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [] }));
    renderPage();
    const empty = await screen.findByTestId("empty-state");
    expect(empty.textContent).toContain("Register your first source");
    expect(screen.queryByText("Import")).toBeNull();
    expect(screen.queryByText(/#\d+/)).toBeNull();
    // One primary action: the header button appears only once there is a list.
    expect(screen.queryByText("Register source")).toBeNull();
  });

  it("shows each source's name, status and counts, and opens its detail", async () => {
    handlers.listSources.mockImplementation(() =>
      jsonResponse({
        sources: [
          source({ item_count: 15, gradable_count: 6 }),
          source({ source_id: "synth-e", name: "SYNTH empty", item_count: 0, gradable_count: 0 }),
        ],
      }),
    );
    renderPage();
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
    handlers.listSources.mockImplementation(() =>
      jsonResponse({
        sources: [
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
          source({
            source_id: "synth-b",
            name: "SYNTH building",
            exercise_index: { status: "building", chapters: 0, problems: 0, answers_matched: 0, needs_review: [], error: "" },
          }),
          source({
            source_id: "synth-c",
            name: "SYNTH failed",
            exercise_index: { status: "failed", chapters: 0, problems: 0, answers_matched: 0, needs_review: [], error: "no_rules" },
          }),
          source({ source_id: "synth-d", name: "SYNTH never built", exercise_index: null }),
          source({ source_id: "synth-e", name: "SYNTH old backend" }),
        ],
      }),
    );
    renderPage();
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
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
    nav.go("/admin/question-sources?source=synth-a");
    renderPage();
    const chapters = (await screen.findByTestId("chapter-check")) as HTMLDetailsElement;
    expect(chapters.open).toBe(false);
    expect(chapters.textContent).toContain("Check by chapter");
    expect(chapters.textContent).toContain("SYNTH chapter 1");
    expect((screen.getByTestId("why-not-scored") as HTMLDetailsElement).open).toBe(false);
  });

  it("names the answer book in the detail header only when there is one", async () => {
    handlers.listSources.mockImplementation(() =>
      jsonResponse({
        sources: [
          source({ solution_kb_name: "synth-kb", solution_document_key: "sub/synth-solutions.pdf" }),
          source({ source_id: "synth-b", name: "SYNTH plain" }),
        ],
      }),
    );
    nav.go("/admin/question-sources?source=synth-a");
    renderPage();
    expect(await screen.findByText("Answers in synth-solutions.pdf")).toBeTruthy();
    act(() => nav.go("/admin/question-sources?source=synth-b"));
    await screen.findByRole("heading", { name: "SYNTH plain" });
    expect(screen.queryByText(/^Answers in/)).toBeNull();
  });

  it("tells why a source without questions is empty", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source({ item_count: 0, active_count: 0 })] }));
    handlers.getStats.mockImplementation(() => jsonResponse({ ...stats, total: 0, chapters: [] }));
    nav.go("/admin/question-sources?source=synth-a");
    renderPage();
    expect(await screen.findByText("No questions yet")).toBeTruthy();
    expect(screen.queryByTestId("item-preview")).toBeNull();
  });

  it("says so when the source in the address does not exist", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
    nav.go("/admin/question-sources?source=synth-missing");
    renderPage();
    expect(await screen.findByText("This source does not exist")).toBeTruthy();
    expect(screen.getByText("Back to all sources")).toBeTruthy();
  });

  it("keeps the solution out of the page until an administrator expands it", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
    nav.go("/admin/question-sources?source=synth-a");
    renderPage();

    fireEvent.click(await screen.findByText("SYNTH stem 1.1"));
    await waitFor(() => expect(handlers.getItemPreview).toHaveBeenCalledWith("item-1"));
    expect(screen.queryByText("SYNTH-FINAL", { exact: false })).toBeNull();
    expect(screen.queryByTestId("solution")).toBeNull();

    fireEvent.click(await screen.findByText("Show solution"));
    const solution = await screen.findByTestId("solution");
    expect(solution.textContent).toContain("SYNTH-FINAL");
    expect(solution.textContent).toContain("SYNTH worked solution");
  });

  it("switches a source on at once", async () => {
    handlers.listSources.mockImplementation(() =>
      jsonResponse({ sources: [source(), source({ source_id: "synth-b", name: "SYNTH source B" })] }),
    );
    handlers.setEnabled.mockImplementation((id, enabled) => jsonResponse({ source: source({ source_id: id, enabled }) }));
    renderPage();
    const switches = await screen.findAllByRole("switch");

    fireEvent.click(switches[0]);
    await waitFor(() => expect(handlers.setEnabled).toHaveBeenCalledWith("synth-a", true));

    fireEvent.click(switches[1]);
    await waitFor(() => expect(handlers.setEnabled).toHaveBeenCalledWith("synth-b", true));
  });

  it("opens a newly registered source", async () => {
    handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
    handlers.createSource.mockImplementation(() => jsonResponse({ source: source({ source_id: "synth-new", name: "SYNTH new" }) }));
    renderPage();
    fireEvent.click(await screen.findByText("Register source"));
    handlers.listSources.mockImplementation(() =>
      jsonResponse({ sources: [source(), source({ source_id: "synth-new", name: "SYNTH new" })] }),
    );
    await fillNewSource("SYNTH new");
    fireEvent.click(screen.getByText("Save"));
    await waitFor(() => expect(nav.get()).toBe("source=synth-new"));
    expect(await screen.findByRole("heading", { name: "SYNTH new" })).toBeTruthy();
  });
});
