// MIT-licensed project file (not derived from DeepTutor sources).
// Shared question source fixtures and form interactions.
import { fireEvent, render, screen, within } from "@testing-library/react";
import { createElement, type ComponentType } from "react";
import { vi } from "vitest";

import { initI18n } from "@/i18n/init";
import * as auth from "@/lib/auth";
import type {
  LibraryBook,
  PreviewItem,
  PreviewSolution,
  QuestionSource,
  SourceStats,
} from "@/lib/question-sources-api";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";
import { nav } from "@/tests/helpers/question-sources-navigation";

export { jsonResponse };

initI18n("en");

export function renderQuestionSourcesPage(page: ComponentType) {
  return render(
    <div
      onClick={(event) => {
        const anchor = (event.target as Element | null)?.closest("a[href]");
        const href = anchor?.getAttribute("href");
        if (href && !event.defaultPrevented) {
          event.preventDefault();
          nav.go(href);
        }
      }}
    >
      {createElement(page)}
    </div>,
  );
}

// Synthetic data only.
export const source = (over: Partial<QuestionSource> = {}): QuestionSource => ({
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

export const stats: SourceStats = {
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

export const item: PreviewItem = {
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

export type ItemDetail = { item: PreviewItem; solutions: PreviewSolution[] };
export type ItemPage = { items: PreviewItem[]; total: number; limit: number; offset: number };

export const handlers = {
  books: [] as LibraryBook[],
  listSources: vi.fn<() => Response | Promise<Response>>(),
  createSource: vi.fn<(req: RecordedFetch) => Response | Promise<Response>>(),
  updateSource: vi.fn<(id: string, req: RecordedFetch) => Response | Promise<Response>>(),
  setEnabled: vi.fn<(id: string, enabled: boolean) => Response | Promise<Response>>(),
  getStats: vi.fn<(id: string) => Response | Promise<Response>>(),
  listItems: vi.fn<(id: string, req: RecordedFetch) => Response | Promise<Response>>(),
  getItemPreview: vi.fn<(id: string) => Response | Promise<Response>>(),
};

/** A new source the shortest way: a question book, 「没有答案」, and a typed name. */
export async function fillNewSource(name: string) {
  fireEvent.click(screen.getAllByText("Choose a book")[0]);
  fireEvent.click(
    await within(await screen.findByTestId("book-picker-results")).findByText("SYNTH Algebra"),
  );
  fireEvent.click(screen.getByLabelText(/^No answers/));
  fireEvent.change(screen.getByPlaceholderText("e.g. Linear Algebra, 4th ed. exercises"), {
    target: { value: name },
  });
}

export function resetQuestionSources() {
  auth.invalidateAuthStatusCache();
  nav.go("/admin/question-sources");
  handlers.books = [
    { kb_name: "synth-kb", document_key: "synth-book-a.pdf", title: "SYNTH Algebra", edition: "4" },
    {
      kb_name: "synth-kb",
      document_key: "synth-solutions.pdf",
      title: "SYNTH Algebra solutions",
      edition: "",
    },
    {
      kb_name: "synth-kb-2",
      document_key: "synth-guide.pdf",
      title: "SYNTH Algebra 学习指导",
      edition: "2",
    },
  ];
  handlers.listSources.mockReset().mockImplementation(() => jsonResponse({ sources: [] }));
  handlers.createSource.mockReset();
  handlers.updateSource.mockReset();
  handlers.setEnabled.mockReset();
  handlers.getStats.mockReset().mockImplementation(() => jsonResponse(stats));
  handlers.listItems
    .mockReset()
    .mockImplementation(() => jsonResponse({ items: [item], total: 1, limit: 10, offset: 0 }));
  handlers.getItemPreview.mockReset().mockImplementation(() =>
    jsonResponse({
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
    }),
  );

  stubFetch((req) => {
    if (req.pathname === "/api/auth/status") {
      return jsonResponse({ enabled: true, authenticated: true, role: "admin" });
    }
    if (req.pathname === "/api/question-bank/books" && req.method === "GET") {
      return jsonResponse({ books: handlers.books });
    }
    if (req.pathname === "/api/question-bank/sources" && req.method === "GET") {
      return handlers.listSources();
    }
    if (req.pathname === "/api/question-bank/sources" && req.method === "POST") {
      return handlers.createSource(req);
    }
    const enabledMatch = req.pathname.match(/^\/api\/question-bank\/sources\/([^/]+)\/enabled$/);
    if (enabledMatch && req.method === "POST") {
      const body = req.json() as { enabled: boolean };
      return handlers.setEnabled(decodeURIComponent(enabledMatch[1]), body.enabled);
    }
    const statsMatch = req.pathname.match(/^\/api\/question-bank\/sources\/([^/]+)\/stats$/);
    if (statsMatch && req.method === "GET") {
      return handlers.getStats(decodeURIComponent(statsMatch[1]));
    }
    const itemsMatch = req.pathname.match(/^\/api\/question-bank\/sources\/([^/]+)\/items$/);
    if (itemsMatch && req.method === "GET") {
      return handlers.listItems(decodeURIComponent(itemsMatch[1]), req);
    }
    const updateMatch = req.pathname.match(/^\/api\/question-bank\/sources\/([^/]+)$/);
    if (updateMatch && req.method === "PUT") {
      return handlers.updateSource(decodeURIComponent(updateMatch[1]), req);
    }
    const previewMatch = req.pathname.match(/^\/api\/question-bank\/items\/([^/]+)$/);
    if (previewMatch && req.method === "GET") {
      return handlers.getItemPreview(decodeURIComponent(previewMatch[1]));
    }
    return undefined;
  });
}

export function cleanupQuestionSources() {
  vi.unstubAllGlobals();
  auth.invalidateAuthStatusCache();
}

export const detailFor = (n: number): ItemDetail => ({
  item: { ...item, item_id: `item-${n}`, number_label: `1.${n}`, stem: `SYNTH stem 1.${n}` },
  solutions: [
    {
      origin: "official",
      solution_ref: "",
      text: `SYNTH solution ${n}`,
      final_answer: `SYNTH-FINAL-${n}`,
      accepted_answers: [],
      verification_status: "verified",
      method: "",
      report: "",
    },
  ],
});

export async function openItemPreview(page: ComponentType) {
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
  renderQuestionSourcesPage(page);
  await screen.findByText("SYNTH stem 1.2");
}
