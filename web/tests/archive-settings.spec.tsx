// Modified by the Gradus project, 2026.
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import "./fixtures/mock-academic-metadata";

import { initI18n } from "@/i18n/init";
import ArchiveSettingsSection from "@/features/settings/sections/ArchiveSettingsSection";
import { useArchiveData } from "@/features/settings/sections/use-archive-data";
import type { SessionSummary } from "@/lib/session-api";

initI18n("en");

const fixture = vi.hoisted(() => ({
  sessions: [] as SessionSummary[],
  courses: [] as Record<string, unknown>[],
  list: vi.fn(),
  remove: vi.fn(),
  organize: vi.fn(),
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: fixture.push }),
}));
vi.mock("@/context/AppShellContext", () => ({
  useAppShell: () => ({ activeSessionId: null, setActiveSessionId: vi.fn() }),
}));
vi.mock("@/lib/session-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/session-api")>()),
  listAllSessions: (...args: unknown[]) => fixture.list(...args),
  deleteSession: (...args: unknown[]) => fixture.remove(...args),
  updateSessionOrganization: (...args: unknown[]) => fixture.organize(...args),
}));
vi.mock("@/lib/learning-api", () => ({
  fetchMasteryTopicIndex: async () => [],
}));
vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  listCourses: async () => ({ courses: [...fixture.courses] }),
}));
vi.mock("@/lib/course-map-api", () => ({
  EMPTY_COURSE_MAP: { courses: [], sessions: {} },
  fetchCourseMap: async () => ({ courses: [], sessions: {} }),
}));
vi.mock("@/lib/session-events", () => ({
  notifySessionsChanged: vi.fn(),
}));

beforeEach(() => {
  fixture.courses = [
    {
      course_id: "geo",
      canonical_name: "Geometry course",
      discipline: "math",
      status: "archived",
      updated_at: 1,
    },
  ];
  fixture.sessions = [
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
  fixture.list.mockImplementation(async () => [...fixture.sessions]);
  fixture.remove.mockImplementation(async (id: string) => {
    fixture.sessions = fixture.sessions.filter((row) => row.session_id !== id);
  });
  fixture.organize.mockImplementation(async (id: string) => {
    fixture.sessions = fixture.sessions.map((row) =>
      row.session_id === id
        ? { ...row, preferences: { archived: false } }
        : row,
    );
  });
});

// The archive is the only archive page: these behaviours hold for every
// role because every role renders this same component.
it("lists only archived chats, never active conversations", async () => {
  render(<ArchiveSettingsSection />);
  await screen.findByText("Archived algebra");
  expect(screen.getByText("Archived geometry")).toBeTruthy();
  expect(screen.queryByText("Active chat")).toBeNull();
});

it("restores a record in its originating workspace from the account-wide archive", async () => {
  fixture.sessions[1].content_workspace_id = "ws_other";
  render(<ArchiveSettingsSection />);
  await screen.findByText("Archived algebra");
  fireEvent.click(screen.getAllByRole("button", { name: "Restore" })[0]);
  await waitFor(() =>
    expect(fixture.organize).toHaveBeenCalledWith(
      "archive-a",
      { archived: false },
      "ws_other",
    ),
  );
});

it("confirms permanent delete and keeps failed deletions visible", async () => {
  fixture.remove.mockImplementation(async (id: string) => {
    if (id === "archive-b") throw new Error("offline");
    fixture.sessions = fixture.sessions.filter((row) => row.session_id !== id);
  });
  render(<ArchiveSettingsSection />);
  await screen.findByText("Archived algebra");

  fireEvent.click(
    screen.getByRole("button", { name: "Delete Archived geometry permanently" }),
  );
  const dialog = await screen.findByRole("alertdialog");
  expect(fixture.remove).not.toHaveBeenCalled();
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete permanently" }),
  );

  await screen.findByRole("alert");
  await waitFor(() =>
    expect(fixture.remove).toHaveBeenCalledWith("archive-b", ""),
  );
  expect(screen.getByText("Archived geometry")).toBeInTheDocument();
});

it("shows one mixed list with a counted type filter, not separate sections", async () => {
  render(<ArchiveSettingsSection />);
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
  render(<ArchiveSettingsSection />);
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
  render(<ArchiveSettingsSection />);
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
  fixture.courses = [];
  fixture.sessions = fixture.sessions.filter(
    (row) => !row.preferences?.archived,
  );
  render(<ArchiveSettingsSection />);
  await screen.findByText("No archived content.");
  expect(screen.queryByRole("searchbox")).toBeNull();
});

it("shows the per-filter empty state when only the other type has content", async () => {
  fixture.courses = [];
  render(<ArchiveSettingsSection />);
  await screen.findByText("Archived algebra");
  fireEvent.click(screen.getByRole("button", { name: "Courses 0" }));
  expect(screen.getByText("No archived courses.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Chats 2" }));
  expect(screen.getByText("Archived algebra")).toBeTruthy();
});

// Bulk clean: the same toolbar for every role, built on
// the per-item delete API because no bulk endpoint exists.
it("shows the bulk toolbar with delete disabled until a selection exists", async () => {
  render(<ArchiveSettingsSection />);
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
  render(<ArchiveSettingsSection />);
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
  expect(fixture.remove).not.toHaveBeenCalled();
  fireEvent.click(
    within(dialog).getByRole("button", { name: "Delete selected" }),
  );

  await waitFor(() => expect(fixture.remove).toHaveBeenCalledTimes(2));
  expect(fixture.remove).toHaveBeenCalledWith("archive-a", "");
  expect(fixture.remove).toHaveBeenCalledWith("archive-b", "");
  await waitFor(() =>
    expect(screen.queryByText("Archived algebra")).toBeNull(),
  );
  expect(screen.queryByText("Archived geometry")).toBeNull();
});

it("cancelling the bulk confirmation deletes nothing", async () => {
  render(<ArchiveSettingsSection />);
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
  expect(fixture.remove).not.toHaveBeenCalled();
  expect(screen.getByText("Archived algebra")).toBeTruthy();
  expect(screen.getByText("Archived geometry")).toBeTruthy();
});

it("reports partial failures and keeps the failed chat in the list", async () => {
  fixture.remove.mockImplementation(async (id: string) => {
    if (id === "archive-b") throw new Error("offline");
    fixture.sessions = fixture.sessions.filter((row) => row.session_id !== id);
  });
  render(<ArchiveSettingsSection />);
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
  render(<ArchiveSettingsSection />);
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

  await waitFor(() => expect(fixture.remove).toHaveBeenCalledTimes(1));
  expect(fixture.remove).toHaveBeenCalledWith("archive-a", "");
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
  render(<ArchiveSettingsSection />);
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
  render(<ArchiveSettingsSection />);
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

  await waitFor(() => expect(fixture.remove).toHaveBeenCalledTimes(1));
  expect(fixture.remove).toHaveBeenCalledWith("archive-b", "");
  // The hidden chat was never touched: clearing the search brings it back.
  fireEvent.change(
    screen.getByRole("searchbox", { name: "Search archived chats" }),
    { target: { value: "" } },
  );
  expect(await screen.findByText("Archived algebra")).toBeTruthy();
});

it("clears the selection after a successful bulk delete", async () => {
  render(<ArchiveSettingsSection />);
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
  let resolveFirst!: () => void;
  fixture.remove.mockImplementationOnce(
    () =>
      new Promise<void>((resolve) => {
        resolveFirst = resolve;
      }),
  );
  const { result } = renderHook(() => useArchiveData());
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
  expect(fixture.remove).toHaveBeenCalledTimes(1);

  await act(async () => {
    resolveFirst();
    await first;
  });
  expect(fixture.remove).toHaveBeenCalledTimes(1);
  expect(fixture.remove).toHaveBeenCalledWith("archive-a", "");
});
