// Modified by the Gradus project, 2026.
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";

import { initI18n } from "@/i18n/init";
import { invalidateClientCache } from "@/core/client-cache";
import ArchiveSettingsSection from "@/features/settings/sections/ArchiveSettingsSection";
import { useArchiveData } from "@/features/settings/sections/use-archive-data";
import type { SessionSummary } from "@/lib/session-api";
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from "@/tests/helpers/boundary";

initI18n("en");

const routerPush = vi.hoisted(() => vi.fn());

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: routerPush }),
}));

let sessions: SessionSummary[] = [];
let courses: Record<string, unknown>[] = [];
let calls: RecordedFetch[] = [];
let customDelete: ((id: string, req: RecordedFetch) => Response | Promise<Response>) | null = null;

beforeEach(() => {
  routerPush.mockReset();
  invalidateClientCache("sessions:");
  customDelete = null;
  courses = [
    {
      course_id: "geo",
      canonical_name: "Geometry course",
      discipline: "math",
      status: "archived",
      updated_at: 1,
    },
  ];
  sessions = [
    { session_id: "active", title: "Active chat", preferences: {} },
    {
      session_id: "archive-a",
      title: "Archived algebra",
      preferences: { archived: true },
    },
    {
      session_id: "archive-b",
      title: "Archived geometry",
      preferences: { archived: true },
    },
  ].map((row) => ({
    id: row.session_id,
    created_at: 1,
    updated_at: 1,
    message_count: 2,
    last_message: "",
    ...row,
  }));

  ({ calls } = stubFetch((req) => {
    if (req.pathname === "/api/sessions" && req.method === "GET") {
      return jsonResponse({ sessions: [...sessions] });
    }
    const orgMatch = req.pathname.match(/^\/api\/sessions\/([^/]+)\/organization$/);
    if (orgMatch && req.method === "PATCH") {
      const id = decodeURIComponent(orgMatch[1]);
      const patch = req.json() as Record<string, unknown>;
      sessions = sessions.map((row) =>
        row.session_id === id
          ? { ...row, preferences: { ...(row.preferences ?? {}), ...patch } }
          : row,
      );
      const updated = sessions.find((row) => row.session_id === id);
      return jsonResponse({ session: updated ?? { session_id: id } });
    }
    const deleteMatch = req.pathname.match(/^\/api\/sessions\/([^/]+)$/);
    if (deleteMatch && req.method === "DELETE") {
      const id = decodeURIComponent(deleteMatch[1]);
      if (customDelete) return customDelete(id, req);
      sessions = sessions.filter((row) => row.session_id !== id);
      return jsonResponse({ deleted: true });
    }
    if (req.pathname === "/api/mastery-paths/topics/index" && req.method === "GET") {
      return jsonResponse({ topics: [] });
    }
    if (req.pathname === "/api/courses" && req.method === "GET") {
      return jsonResponse({ courses: [...courses] });
    }
    if (req.pathname === "/api/courses/session-map" && req.method === "GET") {
      return jsonResponse({ courses: [], sessions: {} });
    }
    const restoreMatch = req.pathname.match(/^\/api\/courses\/([^/]+)\/restore$/);
    if (restoreMatch && req.method === "POST") {
      const courseId = decodeURIComponent(restoreMatch[1]);
      const course = courses.find((c) => c.course_id === courseId) ?? { course_id: courseId };
      return jsonResponse({ course });
    }
    return undefined;
  }));
});

function renderArchive() {
  return render(
    <AppShellTestProvider>
      <ArchiveSettingsSection />
    </AppShellTestProvider>,
  );
}

const deleteCalls = () =>
  calls.filter((c) => c.method === "DELETE" && /^\/api\/sessions\/[^/]+$/.test(c.pathname));

const organizeCalls = () =>
  calls.filter(
    (c) => c.method === "PATCH" && /^\/api\/sessions\/[^/]+\/organization$/.test(c.pathname),
  );

// The archive is the only archive page: these behaviours hold for every
// role because every role renders this same component.
it("lists only archived chats, never active conversations", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");
  expect(screen.getByText("Archived geometry")).toBeTruthy();
  expect(screen.queryByText("Active chat")).toBeNull();
});

it("restores a record in its originating workspace from the account-wide archive", async () => {
  sessions[1].content_workspace_id = "ws_other";
  renderArchive();
  await screen.findByText("Archived algebra");
  fireEvent.click(screen.getAllByRole("button", { name: "Restore" })[0]);
  await waitFor(() => expect(organizeCalls()).toHaveLength(1));
  expect(organizeCalls()[0].pathname).toBe("/api/sessions/archive-a/organization");
  expect(organizeCalls()[0].searchParams.has("dt_workspace")).toBe(false);
  expect(organizeCalls()[0].json()).toEqual({ archived: false });
});

it("confirms permanent delete and keeps failed deletions visible", async () => {
  customDelete = (id) => {
    if (id === "archive-b") return jsonResponse({ detail: "offline" }, 503);
    sessions = sessions.filter((row) => row.session_id !== id);
    return jsonResponse({ deleted: true });
  };
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.click(
    screen.getByRole("button", { name: "Delete Archived geometry permanently" }),
  );
  const dialog = await screen.findByRole("alertdialog");
  expect(deleteCalls()).toHaveLength(0);
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete permanently" }),
  );

  await screen.findByRole("alert");
  await waitFor(() => expect(deleteCalls()).toHaveLength(1));
  expect(deleteCalls()[0].pathname).toBe("/api/sessions/archive-b");
  expect(deleteCalls()[0].searchParams.has("dt_workspace")).toBe(false);
  expect(screen.getByText("Archived geometry")).toBeInTheDocument();
});

it("shows one mixed list with a counted type filter, not separate sections", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");
  // Already there when the chats appear: it never pushes them down afterwards.
  expect(screen.getByText("Geometry course")).toBeTruthy();
  expect(screen.queryByText("shell.archive.coursesFailed")).toBeNull();
  // One toolbar with the segmented filter and its counts.
  expect(screen.getByRole("button", { name: "All 3" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.getByRole("button", { name: "Chats 2" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Courses 1" })).toBeTruthy();
});

it("filters the mixed list by type", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.click(screen.getByRole("button", { name: "Courses 1" }));
  expect(screen.queryByText("Archived algebra")).toBeNull();
  expect(screen.queryByText("Archived geometry")).toBeNull();
  expect(screen.getByText("Geometry course")).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Chats 2" }));
  expect(screen.getByText("Archived algebra")).toBeTruthy();
  expect(screen.queryByText("Geometry course")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "All 3" }));
  expect(screen.getByText("Geometry course")).toBeTruthy();
  expect(screen.getByText("Archived geometry")).toBeTruthy();
});

it("gives course rows no checkbox and select-all covers chats only", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  // Courses are never deletable: the row renders no
  // checkbox at all, only its restore action.
  expect(
    screen.queryByRole("checkbox", { name: "Select Geometry course" }),
  ).toBeNull();
  expect(screen.getByText("Geometry course")).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Restore course" }),
  ).toBeTruthy();

  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  // Only the two chats are selected; the course never joins the bulk action.
  expect(screen.getByText("2 selected")).toBeTruthy();
  expect(
    screen.queryByRole("checkbox", { name: "Select Geometry course" }),
  ).toBeNull();
});

it("shows one empty state for the whole tab and per filter", async () => {
  courses = [];
  sessions = sessions.filter((row) => !row.preferences?.archived);
  renderArchive();
  await screen.findByText("No archived content.");
  expect(screen.queryByRole("searchbox")).toBeNull();
});

it("shows the per-filter empty state when only the other type has content", async () => {
  courses = [];
  renderArchive();
  await screen.findByText("Archived algebra");
  fireEvent.click(screen.getByRole("button", { name: "Courses 0" }));
  expect(screen.getByText("No archived courses.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Chats 2" }));
  expect(screen.getByText("Archived algebra")).toBeTruthy();
});

// Bulk clean: the same toolbar for every role, built on
// the per-item delete API because no bulk endpoint exists.
it("shows the bulk toolbar with delete disabled until a selection exists", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");
  expect(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
  ).toBeTruthy();
  expect(screen.getByRole("checkbox", { name: "Select all" })).toBeTruthy();
  expect(
    screen.getByRole("button", { name: "Delete selected" }),
  ).toBeDisabled();
});

it("deletes exactly the selected chats after confirmation", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Archived algebra" }),
  );
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Archived geometry" }),
  );
  expect(screen.getByText("2 selected")).toBeTruthy();
  const trigger = screen.getByRole("button", { name: "Delete selected" });
  expect(trigger).toBeEnabled();
  fireEvent.click(trigger);

  const dialog = await screen.findByRole("alertdialog");
  expect(
    within(dialog).getByText(
      "Permanently delete the selected chats (2)? This cannot be undone.",
    ),
  ).toBeTruthy();
  expect(deleteCalls()).toHaveLength(0);
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete selected" }),
  );

  await waitFor(() => expect(deleteCalls()).toHaveLength(2));
  expect(deleteCalls().map((c) => c.pathname)).toEqual([
    "/api/sessions/archive-a",
    "/api/sessions/archive-b",
  ]);
  expect(deleteCalls().every((c) => !c.searchParams.has("dt_workspace"))).toBe(true);
  await waitFor(() =>
    expect(screen.queryByText("Archived algebra")).toBeNull(),
  );
  expect(screen.queryByText("Archived geometry")).toBeNull();
});

it("cancelling the bulk confirmation deletes nothing", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Archived algebra" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

  await waitFor(() =>
    expect(screen.queryByRole("alertdialog")).toBeNull(),
  );
  expect(deleteCalls()).toHaveLength(0);
  expect(screen.getByText("Archived algebra")).toBeTruthy();
  expect(screen.getByText("Archived geometry")).toBeTruthy();
});

it("reports partial failures and keeps the failed chat in the list", async () => {
  customDelete = (id) => {
    if (id === "archive-b") return jsonResponse({ detail: "offline" }, 503);
    sessions = sessions.filter((row) => row.session_id !== id);
    return jsonResponse({ deleted: true });
  };
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete selected" }),
  );

  expect(
    await screen.findByText(
      "1 of the selected chats could not be deleted and remain in the list.",
    ),
  ).toBeTruthy();
  await waitFor(() =>
    expect(screen.queryByText("Archived algebra")).toBeNull(),
  );
  expect(screen.getByText("Archived geometry")).toBeTruthy();
});

it("search filters the list and select-all only covers visible chats", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
    { target: { value: "algebra" } },
  );
  expect(screen.queryByText("Archived geometry")).toBeNull();
  expect(screen.queryByText("Geometry course")).toBeNull();

  fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
  expect(screen.getByText("1 selected")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete selected" }),
  );

  await waitFor(() => expect(deleteCalls()).toHaveLength(1));
  expect(deleteCalls()[0].pathname).toBe("/api/sessions/archive-a");
  expect(deleteCalls()[0].searchParams.has("dt_workspace")).toBe(false);
  await waitFor(() =>
    expect(screen.queryByText("Archived algebra")).toBeNull(),
  );
  // The query still filters the reloaded list; clear it to see the survivor.
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
    { target: { value: "" } },
  );
  expect(screen.getByText("Archived geometry")).toBeTruthy();
});

it("shows the search empty state when nothing matches", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
    { target: { value: "no such chat" } },
  );
  expect(
    screen.getByText("No archived chats match your search."),
  ).toBeTruthy();
});

it("never deletes selections the search hides", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  // Select algebra, then filter it out of view: the selection is pruned.
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Archived algebra" }),
  );
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
    { target: { value: "geometry" } },
  );
  expect(screen.queryByText("Archived algebra")).toBeNull();
  expect(screen.queryByText("1 selected")).toBeNull();

  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Archived geometry" }),
  );
  expect(screen.getByText("1 selected")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));
  const dialog = await screen.findByRole("alertdialog");
  expect(
    within(dialog).getByText(
      "Permanently delete the selected chats (1)? This cannot be undone.",
    ),
  ).toBeTruthy();
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete selected" }),
  );

  await waitFor(() => expect(deleteCalls()).toHaveLength(1));
  expect(deleteCalls()[0].pathname).toBe("/api/sessions/archive-b");
  expect(deleteCalls()[0].searchParams.has("dt_workspace")).toBe(false);
  // The hidden chat was never touched: clearing the search brings it back.
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
    { target: { value: "" } },
  );
  expect(await screen.findByText("Archived algebra")).toBeTruthy();
});

it("clears the selection after a successful bulk delete", async () => {
  renderArchive();
  await screen.findByText("Archived algebra");

  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Archived algebra" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));
  const dialog = await screen.findByRole("alertdialog");
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete selected" }),
  );

  await waitFor(() =>
    expect(screen.queryByText("Archived algebra")).toBeNull(),
  );
  expect(screen.getByText("Archived geometry")).toBeTruthy();
  expect(screen.queryByText("1 selected")).toBeNull();
  expect(screen.getByRole("button", { name: "Delete selected" })).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: "Select all" })).not.toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: "Select Archived geometry" }),
  ).not.toBeChecked();
});

it("returns null from a concurrent bulk delete so the caller keeps its state", async () => {
  let resolveFirst!: (res: Response) => void;
  let firstCall = true;
  customDelete = (id) => {
    if (firstCall) {
      firstCall = false;
      return new Promise<Response>((resolve) => {
        resolveFirst = resolve;
      });
    }
    sessions = sessions.filter((row) => row.session_id !== id);
    return jsonResponse({ deleted: true });
  };
  const { result } = renderHook(() => useArchiveData(), {
    wrapper: ({ children }) => <AppShellTestProvider>{children}</AppShellTestProvider>,
  });
  await act(async () => {});
  await waitFor(() => expect(result.current.loading).toBe(false));

  let first!: Promise<{ deleted: string[]; failed: string[] } | null>;
  act(() => {
    first = result.current.removeMany(["archive-a"]);
  });
  await waitFor(() => expect(result.current.busy).toBe("bulk"));

  // A second bulk run while the first is in flight must be a no-op.
  let second!: Promise<{ deleted: string[]; failed: string[] } | null>;
  act(() => {
    second = result.current.removeMany(["archive-b"]);
  });
  expect(await second).toBeNull();
  expect(deleteCalls()).toHaveLength(1);

  await act(async () => {
    sessions = sessions.filter((row) => row.session_id !== "archive-a");
    resolveFirst(jsonResponse({ deleted: true }));
    await first;
  });
  expect(deleteCalls()).toHaveLength(1);
  expect(deleteCalls()[0].pathname).toBe("/api/sessions/archive-a");
  expect(deleteCalls()[0].searchParams.has("dt_workspace")).toBe(false);
});
