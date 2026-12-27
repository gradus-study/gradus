// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import ChatHistorySection from "@/components/space/ChatHistorySection";
import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/core/client-cache";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn() }),
  usePathname: () => "/space/history",
}));

const defaultSearchHit = {
  id: "older",
  session_id: "older",
  title: "Older conversation",
  created_at: 1,
  updated_at: 2,
  message_count: 4,
  last_message: "unrelated ending",
  match_excerpt: "Earlier transcript contains the term",
  match_role: "user",
  match_message_id: 7,
  match_created_at: 1,
};

const searchCalls: Array<{ query: string; signal?: AbortSignal | null }> = [];
let recorded: RecordedFetch[] = [];
let onSearch:
  | ((
      query: string,
      signal?: AbortSignal | null,
    ) => Response | Promise<Response>)
  | null = null;

function renderSection() {
  return render(
    <AppShellTestProvider>
      <ChatHistorySection />
    </AppShellTestProvider>,
  );
}

beforeEach(() => {
  invalidateClientCache("");
  searchCalls.length = 0;
  onSearch = null;
  const stub = stubFetch(async (request) => {
    if (request.pathname === "/api/sessions" && request.method === "GET") {
      return jsonResponse({
        sessions: [
          {
            id: "recent",
            session_id: "recent",
            title: "Recent chat",
            created_at: 1,
            updated_at: 1,
            message_count: 2,
            last_message: "unrelated ending",
          },
        ],
      });
    }
    if (request.pathname === "/api/mastery-paths/topics/index") {
      return jsonResponse({ topics: [] });
    }
    if (request.pathname === "/api/sessions/search") {
      const query = request.searchParams.get("q") ?? "";
      const init = stub.fetchSpy.mock.calls.at(-1)?.[1] as
        | RequestInit
        | undefined;
      const signal = init?.signal ?? null;
      searchCalls.push({ query, signal });
      if (onSearch) return onSearch(query, signal);
      return jsonResponse({
        sessions: [defaultSearchHit],
        total: 1,
        limit: 100,
        offset: 0,
      });
    }
    if (
      request.pathname.startsWith("/api/sessions/") &&
      request.pathname.endsWith("/organization") &&
      request.method === "PATCH"
    ) {
      return jsonResponse({ session: {} });
    }
    return undefined;
  });
  recorded = stub.calls;
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

it("searches the full account history, then restores the unfiltered index", async () => {
  renderSection();

  expect(await screen.findByText("Recent chat")).toBeInTheDocument();

  vi.useFakeTimers();
  const input = screen.getByPlaceholderText("Search chat history...");
  fireEvent.change(input, { target: { value: "Bayes" } });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });

  expect(searchCalls.map((call) => call.query)).toEqual(["Bayes"]);
  expect(screen.getByText("Older conversation")).toBeInTheDocument();
  expect(screen.queryByText("Recent chat")).toBeNull();

  fireEvent.change(input, { target: { value: "" } });
  expect(screen.getByText("Recent chat")).toBeInTheDocument();
  expect(screen.queryByText("Older conversation")).toBeNull();
});

it("cancels a stale search when the query changes", async () => {
  renderSection();

  expect(await screen.findByText("Recent chat")).toBeInTheDocument();

  vi.useFakeTimers();
  let firstCall = true;
  onSearch = (_query, signal) => {
    if (firstCall) {
      firstCall = false;
      return new Promise((_resolve, reject) => {
        signal?.addEventListener(
          "abort",
          () => reject(new DOMException("Aborted", "AbortError")),
          { once: true },
        );
      });
    }
    return jsonResponse({
      sessions: [defaultSearchHit],
      total: 1,
      limit: 100,
      offset: 0,
    });
  };

  const input = screen.getByPlaceholderText("Search chat history...");
  await act(async () => {
    fireEvent.change(input, { target: { value: "Bay" } });
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });

  await act(async () => {
    fireEvent.change(input, { target: { value: "Bayes" } });
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });

  expect(searchCalls.map((call) => call.query)).toEqual(["Bay", "Bayes"]);
  expect(searchCalls[0].signal?.aborted).toBe(true);
  expect(searchCalls[1].signal?.aborted).toBe(false);
  expect(screen.getByText("Older conversation")).toBeInTheDocument();
});

it("reports a failed transcript search and retries the same query", async () => {
  renderSection();
  expect(await screen.findByText("Recent chat")).toBeInTheDocument();

  vi.useFakeTimers();
  let failOnce = true;
  onSearch = () => {
    if (failOnce) {
      failOnce = false;
      return Promise.reject(new Error("Network unavailable"));
    }
    return jsonResponse({
      sessions: [defaultSearchHit],
      total: 1,
      limit: 100,
      offset: 0,
    });
  };

  fireEvent.change(screen.getByPlaceholderText("Search chat history..."), {
    target: { value: "Bayes" },
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Could not search chat history. Try again.",
  );

  fireEvent.click(screen.getByRole("button", { name: "Retry" }));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  expect(searchCalls.map((call) => call.query)).toEqual(["Bayes", "Bayes"]);
  expect(searchCalls[1].signal).toBeInstanceOf(AbortSignal);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("Older conversation")).toBeInTheDocument();
});

it("restores an archived search match in its own workspace", async () => {
  renderSection();
  expect(await screen.findByText("Recent chat")).toBeInTheDocument();

  vi.useFakeTimers();
  onSearch = () =>
    jsonResponse({
      sessions: [
        {
          id: "older",
          session_id: "older",
          title: "Archived chat",
          created_at: 1,
          updated_at: 2,
          message_count: 4,
          last_message: "",
          content_workspace_id: "other-workspace",
          preferences: { archived: true },
          match_excerpt: "Bayes",
          match_role: "user",
          match_message_id: 7,
          match_created_at: 1,
        },
      ],
      total: 1,
      limit: 100,
      offset: 0,
    });

  fireEvent.change(screen.getByLabelText("Filter by archive status"), {
    target: { value: "archived" },
  });
  fireEvent.change(screen.getByPlaceholderText("Search chat history..."), {
    target: { value: "Bayes" },
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(300);
  });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Unarchive" }));
  });

  const restoreCall = recorded.find(
    (call) =>
      call.pathname === "/api/sessions/older/organization" &&
      call.method === "PATCH",
  );
  expect(restoreCall).toBeDefined();
  expect(restoreCall!.json()).toEqual({ archived: false });
  expect(restoreCall!.searchParams.get("dt_workspace")).toBe("other-workspace");
});
