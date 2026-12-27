// MIT-licensed project file (not derived from DeepTutor sources).
// Question item preview loading and filtering.

import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import QuestionSourcesPage from "@/app/(admin)/admin/question-sources/page";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PreviewItem, PreviewSolution } from "@/lib/question-sources-api";
import { nav } from "@/tests/helpers/question-sources-navigation";
import { jsonResponse, source, stats, item, handlers, renderQuestionSourcesPage, cleanupQuestionSources, resetQuestionSources } from "@/tests/helpers/question-sources";

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void; reject: (reason: unknown) => void };
function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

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

type ItemDetail = { item: PreviewItem; solutions: PreviewSolution[] };
type ItemPage = { items: PreviewItem[]; total: number; limit: number; offset: number };
const detailFor = (n: number): ItemDetail => ({
  item: { ...item, item_id: `item-${n}`, number_label: `1.${n}`, stem: `SYNTH stem 1.${n}` },
  solutions: [
    { origin: "official", solution_ref: "", text: `SYNTH solution ${n}`, final_answer: `SYNTH-FINAL-${n}`, accepted_answers: [], verification_status: "verified" as const, method: "", report: "" },
  ],
});

async function openPreview() {
  handlers.listSources.mockImplementation(() => jsonResponse({ sources: [source()] }));
  handlers.listItems.mockImplementation(() =>
    jsonResponse({
      items: [
        { ...item, item_id: "item-1", number_label: "1.1", stem: "SYNTH stem 1.1" },
        { ...item, item_id: "item-2", number_label: "1.2", stem: "SYNTH stem 1.2" },
      ],
      total: 2,
      limit: 10,
      offset: 0,
    }),
  );
  nav.go("/admin/question-sources?source=synth-a");
  renderPage();
  await screen.findByText("SYNTH stem 1.2");
}

describe("item preview robustness", () => {
  it("ignores a slow answer for an item that is no longer open", async () => {
    await openPreview();
    const first = deferred<Response>();
    handlers.getItemPreview.mockImplementation((id: string) =>
      id === "item-1" ? first.promise : jsonResponse(detailFor(2)),
    );
    fireEvent.click(screen.getByText("SYNTH stem 1.1"));
    fireEvent.click(screen.getByText("SYNTH stem 1.2"));
    const showButton = (await screen.findByText("Show solution")).closest("button") as HTMLButtonElement;
    await waitFor(() => expect(showButton.disabled).toBe(false));
    fireEvent.click(showButton);
    await act(async () => {
      first.resolve(jsonResponse(detailFor(1)));
    });
    const solution = await screen.findByTestId("solution");
    expect(solution.textContent).toContain("SYNTH-FINAL-2");
    expect(solution.textContent).not.toContain("SYNTH-FINAL-1");
  });

  it("shows a per-item error and clears it after a later successful open", async () => {
    await openPreview();
    handlers.getItemPreview.mockImplementationOnce(() => jsonResponse({ detail: "SYNTH boom" }, 500));
    fireEvent.click(screen.getByText("SYNTH stem 1.1"));
    expect(await screen.findByText("SYNTH boom")).toBeTruthy();
    handlers.getItemPreview.mockImplementationOnce(() => jsonResponse(detailFor(2)));
    fireEvent.click(screen.getByText("SYNTH stem 1.2"));
    await waitFor(() => expect(screen.queryByText("SYNTH boom")).toBeNull());
  });

  it("applies only the latest item list when the chapter changes quickly", async () => {
    await openPreview();
    const slow = deferred<Response>();
    handlers.listItems.mockReset();
    handlers.listItems
      .mockImplementationOnce(() => slow.promise)
      .mockImplementationOnce(() =>
        jsonResponse({
          items: [{ ...item, item_id: "item-9", number_label: "9.9", stem: "SYNTH latest" }],
          total: 1,
          limit: 10,
          offset: 0,
        } satisfies ItemPage),
      );
    await screen.findByRole("option", { name: "SYNTH chapter 1" });
    const select = screen.getByLabelText("Chapter");
    fireEvent.change(select, { target: { value: "ch01" } });
    fireEvent.change(select, { target: { value: (select as HTMLSelectElement).options[0].value } });
    await screen.findByText("SYNTH latest");
    await act(async () => {
      slow.resolve(
        jsonResponse({
          items: [{ ...item, item_id: "item-8", number_label: "8.8", stem: "SYNTH stale" }],
          total: 1,
          limit: 10,
          offset: 0,
        } satisfies ItemPage),
      );
    });
    expect(screen.queryByText("SYNTH stale")).toBeNull();
    expect(screen.getByText("SYNTH latest")).toBeTruthy();
  });

  it("can filter to items that have no chapter", async () => {
    handlers.getStats.mockImplementation(() =>
      jsonResponse({ ...stats, chapters: [{ chapter_key: "", chapter_label: "", count: 1 }, ...stats.chapters] }),
    );
    await openPreview();
    await screen.findByRole("option", { name: "(no chapter)" });
    handlers.listItems.mockClear();
    fireEvent.change(screen.getByLabelText("Chapter"), { target: { value: "::none" } });
    await waitFor(() => expect(handlers.listItems).toHaveBeenCalled());
    const req = handlers.listItems.mock.calls[0][1];
    expect(req.searchParams.get("chapter_key")).toBe("");
  });
});
