// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The course draft card becomes a summary that opens the draft page, the
 * page's ⋯ menu, the edit-then-continue loop and the version list.
 *
 * These tests exercise the draft page: the whole card opens on click / Enter /
 * Space, the ⋯ menu and its items do not; abandon asks first and then removes the card; a save
 * sends the learner's own summary with the conversation; AI changes are shown by colour with
 * visually hidden words; a removed section stays visible under 「只看改动」; the current version
 * never offers restore.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18n from "i18next";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { CourseDraftCard } from "@/components/space/learning/CourseDraftCard";
import { ChatMessageList } from "@/features/chat/messages/ChatMessageList";
import { CourseDraftHistory } from "@/lib/course-draft-history";
import {
  CourseApiError,
  type CourseDraft,
  type CourseDraftCandidate,
  type CourseDraftSnapshot,
  type CourseDraftVersion,
} from "@/lib/course-api";
import { initI18n } from "@/i18n/init";
import type { MapModule } from "@/lib/learning-api";

const mocks = vi.hoisted(() => ({
  fetchDraft: vi.fn(),
  fetchVersion: vi.fn(),
  rerank: vi.fn(),
  confirm: vi.fn(),
  abandon: vi.fn(),
  saveOutline: vi.fn(),
  toggleCandidate: vi.fn(),
  removeSource: vi.fn(),
  restore: vi.fn(),
  listLibraryBooks: vi.fn(),
}));

vi.mock("@/lib/course-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/course-api")>()),
  fetchCourseDraft: mocks.fetchDraft,
  fetchCourseDraftVersion: mocks.fetchVersion,
  rerankCourseDraft: mocks.rerank,
  confirmCourse: mocks.confirm,
  abandonCourseDraft: mocks.abandon,
  saveCourseDraftOutline: mocks.saveOutline,
  setCourseDraftCandidate: mocks.toggleCandidate,
  removeCourseDraftSource: mocks.removeSource,
  restoreCourseDraftVersion: mocks.restore,
  listReadableLibraryBooks: mocks.listLibraryBooks,
}));

initI18n("zh");

// Local wall-clock 09:07, so the list's HH:MM reads 09:07 in whatever time zone the runner uses.
const AT_0907 = new Date(2026, 10, 18, 9, 7).getTime() / 1000;

function section(id: string, name: string): MapModule {
  return {
    id,
    name,
    objective: "",
    order: 0,
    mastered: 0,
    total: 1,
    knowledge_points: [
      {
        id: `${id}-kp`,
        name,
        type: "concept",
        prerequisite_ids: [],
        topic_source_ids: [],
        status: "new",
        mastery: 0,
        mastery_source: "",
        override_note: "",
      },
    ],
  };
}

function snapshot(outline: MapModule[], name = "信号与系统"): CourseDraftSnapshot {
  return {
    name,
    outline: outline.map((item, index) => ({
      id: item.id,
      name: item.name,
      objective: item.objective,
      order: index,
      knowledge_points: item.knowledge_points.map((point) => ({
        id: point.id,
        name: point.name,
        type: point.type,
        prerequisite_ids: point.prerequisite_ids,
        topic_source_ids: point.topic_source_ids,
      })),
    })),
    sources: [],
  };
}

function version(
  number: number,
  author: "ai" | "user",
  outline: MapModule[],
  created = AT_0907,
  summary = "",
): CourseDraftVersion {
  return {
    version: number,
    author,
    summary,
    created_at: created,
    current: false,
    snapshot: snapshot(outline),
  };
}

function draft(overrides: Partial<CourseDraft> = {}): CourseDraft {
  const outline = overrides.outline ?? [section("s1", "绪论"), section("s2", "傅里叶变换")];
  const versions = overrides.versions ?? [version(1, "ai", outline)];
  return {
    path_id: "path_1",
    path_revision: 4,
    course: {
      course_id: "crs_1",
      canonical_name: "信号与系统",
      discipline: "engineering",
      path_status: "designing",
      books: [],
      revision: 1,
    },
    outline,
    groups: [
      {
        group: "textbook",
        candidates: [
          {
            id: "cand_1",
            group: "textbook",
            kb_name: "signals_tb",
            title: "Signals and Systems",
            source_kind: "knowledge_base",
            source_id: "signals_tb",
            recommended: true,
            checked: true,
          },
        ],
      },
      { group: "exercise", candidates: [] },
      { group: "upload", candidates: [] },
    ],
    attached: [],
    ranker: "jev",
    versions,
    version: versions[versions.length - 1].version,
    user_modified: versions[versions.length - 1].author === "user",
    ...overrides,
  };
}

function material(id: string, overrides: Partial<CourseDraftCandidate> = {}): CourseDraftCandidate {
  return {
    id,
    group: "textbook",
    kb_name: "signals_tb",
    title: `教材 ${id}`,
    source_kind: "file",
    source_id: `doc_${id}`,
    recommended: false,
    checked: false,
    ...overrides,
  };
}

function card() {
  return document.querySelector<HTMLElement>("[data-course-draft-card]")!;
}

/** The stretched body button: the whole card surface that opens the draft. */
function cardBody() {
  return card().querySelector<HTMLButtonElement>("[data-course-draft-open]")!;
}

function dialog() {
  return screen.getByRole("dialog");
}

async function renderCard(overrides: Partial<CourseDraft> = {}) {
  mocks.fetchDraft.mockResolvedValue(draft(overrides));
  render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" />);
  await waitFor(() => expect(card()).toBeInTheDocument());
}

async function openPanel(overrides: Partial<CourseDraft> = {}) {
  await renderCard(overrides);
  fireEvent.click(cardBody());
  await waitFor(() => expect(dialog()).toBeInTheDocument());
  return dialog();
}

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.fetchDraft.mockResolvedValue(draft());
  mocks.fetchVersion.mockImplementation(async (_pathId: string, number: number) =>
    version(number, "ai", []),
  );
  mocks.confirm.mockResolvedValue({ course: {} });
  mocks.abandon.mockResolvedValue({ abandoned: true, path_id: "path_1", course_id: "crs_1" });
  mocks.saveOutline.mockResolvedValue({});
  mocks.toggleCandidate.mockResolvedValue(draft());
  mocks.removeSource.mockResolvedValue(draft());
  mocks.restore.mockResolvedValue(draft());
  mocks.listLibraryBooks.mockResolvedValue([]);
});

describe("the draft card opens the draft", () => {
  it("opens on a body click and on Enter or Space, and the primary button opens it too", async () => {
    const user = userEvent.setup();
    await renderCard();
    fireEvent.click(cardBody());
    expect(dialog()).toBeInTheDocument();
    fireEvent.click(within(dialog()).getByRole("button", { name: "关闭课程草案" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    cardBody().focus();
    await user.keyboard("{Enter}");
    expect(dialog()).toBeInTheDocument();
    fireEvent.click(within(dialog()).getByRole("button", { name: "关闭课程草案" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    cardBody().focus();
    await user.keyboard(" ");
    expect(dialog()).toBeInTheDocument();
    fireEvent.click(within(dialog()).getByRole("button", { name: "关闭课程草案" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "打开草案" }));
    expect(dialog()).toBeInTheDocument();
    await act(async () => {});
  });

  it("keeps the body a real button with no focusable element nested inside it", async () => {
    await renderCard();
    expect(card()).not.toHaveAttribute("role", "button");
    expect(cardBody()).toBeInTheDocument();
    expect(cardBody().querySelector("button, a, input, select, textarea, [tabindex]")).toBeNull();
  });

  it("the ⋯ trigger and its items never open the draft", async () => {
    await renderCard();
    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    expect(screen.getByRole("menu")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "放弃规划" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  });

  it("disables confirm and abandon while the tutor is streaming", async () => {
    mocks.fetchDraft.mockResolvedValue(draft());
    render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" streaming />);
    await waitFor(() => expect(card()).toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    const menu = screen.getByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "确认创建" })).toBeDisabled();
    expect(within(menu).getByRole("menuitem", { name: "放弃规划" })).toBeDisabled();
  });
});

describe("the card's ⋯ menu", () => {
  it("confirms creation from the menu", async () => {
    await renderCard();
    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "确认创建" }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledWith("crs_1"));
  });

  it("asks before abandoning, then removes the card and tells the conversation", async () => {
    const events: CustomEvent[] = [];
    const listener = (event: Event) => events.push(event as CustomEvent);
    window.addEventListener("dt:course-draft-changed", listener);
    await renderCard();

    fireEvent.click(screen.getByRole("button", { name: "草案选项" }));
    fireEvent.click(within(screen.getByRole("menu")).getByRole("menuitem", { name: "放弃规划" }));
    const confirm = screen.getByRole("alertdialog");
    expect(within(confirm).getByText("放弃规划？")).toBeInTheDocument();
    fireEvent.click(within(confirm).getByRole("button", { name: "放弃规划" }));

    await waitFor(() => expect(mocks.abandon).toHaveBeenCalledWith("path_1", "sess_1"));
    await waitFor(() => expect(document.querySelector("[data-course-draft-card]")).toBeNull());
    expect(events.map((event) => event.detail)).toContainEqual(
      expect.objectContaining({ pathId: "path_1", kind: "abandoned" }),
    );
    window.removeEventListener("dt:course-draft-changed", listener);
  });
});

describe("the draft page's ⋯ menu", () => {
  it("holds abandon and version history", async () => {
    const panel = await openPanel();
    fireEvent.click(within(panel).getByRole("button", { name: "草案选项" }));
    const menu = within(panel).getByRole("menu");
    expect(within(menu).getByRole("menuitem", { name: "版本记录" })).toBeInTheDocument();
    expect(within(menu).getByRole("menuitem", { name: "放弃规划" })).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "确认创建" })).toBeInTheDocument();
  });
});

describe("reordering sections", () => {
  it("has no per-row arrow buttons; the drag handle reorders with the keyboard", async () => {
    const panel = await openPanel();
    expect(within(panel).queryByRole("button", { name: /上移/ })).toBeNull();
    expect(within(panel).queryByRole("button", { name: /下移/ })).toBeNull();

    const names = () =>
      within(panel)
        .getAllByRole("textbox", { name: /^第/ })
        .map((input) => (input as HTMLInputElement).value);
    expect(names()).toEqual(["绪论", "傅里叶变换"]);

    const handle = within(panel).getByRole("button", { name: "调整「绪论」的顺序" });
    expect(handle).toHaveAttribute("aria-keyshortcuts", "ArrowUp ArrowDown");
    handle.focus();
    fireEvent.keyDown(handle, { key: "ArrowDown" });
    expect(names()).toEqual(["傅里叶变换", "绪论"]);
    // Focus stays with the moved row's handle, so repeated presses keep moving it.
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(panel).getByRole("button", { name: "调整「绪论」的顺序" }),
      ),
    );
    fireEvent.keyDown(document.activeElement!, { key: "ArrowUp" });
    expect(names()).toEqual(["绪论", "傅里叶变换"]);
  });
});

describe("saving an edited draft", () => {
  it("sends the learner's summary with the conversation and marks the card edited", async () => {
    const events: CustomEvent[] = [];
    const listener = (event: Event) => events.push(event as CustomEvent);
    window.addEventListener("dt:course-draft-changed", listener);
    const outline = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换"),
      section("s3", "采样定理"),
      section("s4", "z 变换"),
      section("s5", "综合复习"),
    ];
    const panel = await openPanel({ outline });

    fireEvent.change(within(panel).getByDisplayValue("采样定理"), {
      target: { value: "采样定理与重建" },
    });
    fireEvent.click(within(panel).getByRole("button", { name: "删除「综合复习」" }));
    fireEvent.click(within(panel).getByRole("button", { name: "保存修改" }));

    await waitFor(() => expect(mocks.saveOutline).toHaveBeenCalled());
    const [, modules, revision, options] = mocks.saveOutline.mock.calls[0];
    expect(modules).toHaveLength(4);
    expect(modules[2].name).toBe("采样定理与重建");
    expect(revision).toBe(4);
    expect(options).toEqual({
      editSummary: "你修改了草案：第 3 节标题，删除第 5 节",
      sessionId: "sess_1",
    });
    expect(events.map((event) => event.detail)).toContainEqual(
      expect.objectContaining({ pathId: "path_1", kind: "saved" }),
    );
    window.removeEventListener("dt:course-draft-changed", listener);
  });

  it("shows the learner's version on the card as v1 · edited", async () => {
    const outline = [section("s1", "绪论")];
    mocks.fetchDraft.mockResolvedValue(
      draft({ outline, versions: [version(1, "user", outline)], user_modified: true }),
    );
    render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" />);
    expect(await screen.findByText("课程草案 · v1 · 已修改")).toBeInTheDocument();
  });

  it("records a materials-only save as a version with the matching summary", async () => {
    const panel = await openPanel();
    fireEvent.click(within(panel).getByRole("button", { name: "删除「Signals and Systems」" }));
    fireEvent.click(within(panel).getByRole("button", { name: "保存修改" }));

    await waitFor(() => expect(mocks.saveOutline).toHaveBeenCalled());
    expect(mocks.toggleCandidate).toHaveBeenCalledWith("path_1", "cand_1", false);
    expect(mocks.saveOutline).toHaveBeenCalledWith(
      "path_1",
      expect.any(Array),
      4,
      { editSummary: "你修改了草案：资料与知识库", sessionId: "sess_1" },
    );
  });

  it("keeps unsaved edits when a new version arrives and offers an explicit reload", async () => {
    mocks.fetchDraft.mockResolvedValue(draft());
    const view = render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" />);
    await waitFor(() => expect(card()).toBeInTheDocument());
    fireEvent.click(cardBody());
    const panel = dialog();
    fireEvent.change(within(panel).getByDisplayValue("绪论"), {
      target: { value: "我的绪论" },
    });

    const revised = [section("s1", "AI 新绪论"), section("s2", "傅里叶变换")];
    mocks.fetchDraft.mockResolvedValue(
      draft({
        outline: revised,
        versions: [version(1, "ai", [section("s1", "绪论"), section("s2", "傅里叶变换")]), version(2, "ai", revised)],
      }),
    );
    view.rerender(<CourseDraftCard pathId="path_1" revision={2} sessionId="sess_1" />);

    await waitFor(() => expect(within(panel).getByText("有新版本")).toBeInTheDocument());
    // The learner's edit is still there — no silent reset.
    expect(within(panel).getByDisplayValue("我的绪论")).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("button", { name: "载入最新" }));
    expect(within(panel).getByDisplayValue("AI 新绪论")).toBeInTheDocument();
    expect(within(panel).queryByText("有新版本")).toBeNull();
  });

  it("reloads the latest draft after a 409", async () => {
    const panel = await openPanel();
    fireEvent.change(within(panel).getByDisplayValue("绪论"), {
      target: { value: "我的绪论" },
    });
    const before = mocks.fetchDraft.mock.calls.length;
    mocks.saveOutline.mockRejectedValue(new CourseApiError("revision_conflict", 409, "conflict"));
    fireEvent.click(within(panel).getByRole("button", { name: "保存修改" }));

    await waitFor(() => expect(mocks.fetchDraft.mock.calls.length).toBeGreaterThan(before));
    expect(within(panel).getByRole("alert")).toBeInTheDocument();
  });

  it("disables saving while the tutor is streaming", async () => {
    mocks.fetchDraft.mockResolvedValue(draft());
    render(<CourseDraftCard pathId="path_1" revision={1} sessionId="sess_1" streaming />);
    await waitFor(() => expect(card()).toBeInTheDocument());
    fireEvent.click(cardBody());
    const panel = dialog();
    fireEvent.change(within(panel).getByDisplayValue("绪论"), {
      target: { value: "我的绪论" },
    });
    expect(within(panel).getByRole("button", { name: "保存修改" })).toBeDisabled();
    await act(async () => {});
  });
});

describe("the version list", () => {
  it("shows one line per version, marks the current one and restores only the others", async () => {
    const outline = [section("s1", "绪论")];
    const versions = [
      version(1, "ai", outline, AT_0907 - 600),
      version(2, "ai", [section("s1", "绪论（修订）")], AT_0907),
    ];
    const panel = await openPanel({ outline: [section("s1", "绪论（修订）")], versions });
    fireEvent.click(within(panel).getByRole("button", { name: "草案选项" }));
    fireEvent.click(within(panel).getByRole("menuitem", { name: "版本记录" }));

    const history = await screen.findByRole("dialog", { name: "版本记录" });
    expect(within(history).getByRole("button", { name: /查看 v2.*AI.*09:07/ })).toBeInTheDocument();
    expect(within(history).getByText("当前")).toBeInTheDocument();
    const lines = within(history)
      .getAllByRole("listitem")
      .map((row) => row.textContent ?? "");
    expect(lines.some((text) => /v2 · AI · 09:07/.test(text))).toBe(true);

    const rows = within(history).getAllByRole("listitem");
    const current = rows.find((row) =>
      within(row).queryByRole("button", { name: /查看 v2.*AI.*09:07/ }),
    );
    const older = rows.find((row) =>
      within(row).queryByRole("button", { name: /查看 v1.*AI.*08:57/ }),
    );
    expect(current).toBeDefined();
    expect(older).toBeDefined();
    expect(within(current!).queryByRole("button", { name: "恢复" })).toBeNull();
    expect(within(older!).getByRole("button", { name: "恢复" })).toBeInTheDocument();

    fireEvent.click(within(older!).getByRole("button", { name: "恢复" }));
    const confirm = screen.getByRole("alertdialog");
    expect(within(confirm).getByText("恢复此版本？")).toBeInTheDocument();
    fireEvent.click(within(confirm).getByRole("button", { name: "恢复" }));
    await waitFor(() =>
      expect(mocks.restore).toHaveBeenCalledWith("path_1", 1, "sess_1"),
    );
  });

  it("fetches a snapshot only when a version needs it, and when the learner opens one", async () => {
    const v1 = [section("s1", "绪论"), section("s2", "傅里叶变换")];
    const v2 = [section("s1", "绪论"), section("s2", "傅里叶变换与频谱")];
    const v3 = [section("s1", "绪论（三稿）")];
    const outlines: Record<number, MapModule[]> = { 1: v1, 2: v2, 3: v3 };
    // The list endpoint ships the lines without snapshot bodies.
    const versions = [
      version(1, "ai", v1, AT_0907 - 1200),
      version(2, "ai", v2, AT_0907 - 600),
      version(3, "ai", v3, AT_0907),
    ].map((item) => ({ ...item, snapshot: undefined }));
    mocks.fetchVersion.mockImplementation(async (_pathId: string, number: number) =>
      version(number, "ai", outlines[number] ?? []),
    );
    const panel = await openPanel({ outline: v3, versions });

    // The marks need the current and previous snapshots; v1 is not fetched yet.
    await waitFor(() => expect(mocks.fetchVersion).toHaveBeenCalledWith("path_1", 3));
    expect(mocks.fetchVersion).toHaveBeenCalledWith("path_1", 2);
    expect(mocks.fetchVersion).not.toHaveBeenCalledWith("path_1", 1);

    fireEvent.click(within(panel).getByRole("button", { name: "草案选项" }));
    fireEvent.click(within(panel).getByRole("menuitem", { name: "版本记录" }));
    const history = await screen.findByRole("dialog", { name: "版本记录" });
    fireEvent.click(within(history).getByRole("button", { name: /查看 v1/ }));

    await waitFor(() => expect(mocks.fetchVersion).toHaveBeenCalledWith("path_1", 1));
    expect(await within(panel).findByText("傅里叶变换")).toBeInTheDocument();
    expect(within(panel).getByText("正在查看历史版本（只读）。")).toBeInTheDocument();
  });
});

describe("AI change marks", () => {
  it("uses a start stripe plus sr-only words, keeps removed rows under 只看改动", async () => {
    const previous = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换"),
      section("s3", "z 变换"),
    ];
    const current = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换与频谱"),
      section("s4", "采样定理"),
    ];
    const versions = [version(1, "ai", previous), version(2, "ai", current)];
    const panel = await openPanel({ outline: current, versions });

    const changed = within(panel).getByDisplayValue("傅里叶变换与频谱").closest("li")!;
    const added = within(panel).getByDisplayValue("采样定理").closest("li")!;
    const removed = within(panel).getByText("z 变换").closest("li")!;

    expect(changed.className).not.toContain("bg-[var(--warning-surface)]");
    expect(changed.querySelector(".draft-mark-stripe")?.className).toContain(
      "bg-[var(--warning)]",
    );
    expect(within(changed).getByText("AI 改动")).toHaveClass("sr-only");
    expect(changed.className).not.toContain("已改动");

    expect(added.className).not.toContain("bg-[var(--success-surface)]");
    expect(added.querySelector(".draft-mark-stripe")?.className).toContain(
      "bg-[var(--success)]",
    );
    expect(within(added).getByText("新增")).toHaveClass("sr-only");

    expect(removed.className).toContain("bg-[var(--destructive-surface)]");
    expect(within(removed).getByText("z 变换")).toHaveClass("line-through");
    expect(within(removed).getByText("已移除")).toHaveClass("sr-only");

    fireEvent.click(within(panel).getByRole("button", { name: "只看改动" }));
    expect(within(panel).queryByDisplayValue("绪论")).toBeNull();
    expect(within(panel).getByText("z 变换")).toBeInTheDocument();
    // Rows the learner never edited carry colour only — no undo control.
    expect(within(panel).queryByRole("button", { name: /恢复你的版本/ })).toBeNull();
  });

  it("marks a section the AI changed over the learner's own edit, and withdraws it", async () => {
    const v1 = [section("s1", "绪论"), section("s2", "原样")];
    const v2 = [section("s1", "绪论"), section("s2", "学习者改的标题")];
    // The revision mints a fresh id for the renamed section (the builder matches by name), so the
    // override must be recognised from the learner's own text, not the id.
    const v3 = [section("s1", "绪论"), section("s3-ai", "AI 改的标题")];
    const versions = [version(1, "ai", v1), version(2, "user", v2), version(3, "ai", v3)];
    const panel = await openPanel({ outline: v3, versions });

    // One quiet icon button on the overridden row; no sentence block anywhere.
    expect(within(panel).queryByText("覆盖了你的修改")).toBeNull();
    expect(within(panel).getAllByRole("button", { name: /恢复你的版本/ })).toHaveLength(1);
    fireEvent.click(
      within(panel).getByRole("button", { name: "恢复你的版本：学习者改的标题" }),
    );

    await waitFor(() => expect(mocks.saveOutline).toHaveBeenCalled());
    const [, modules, , options] = mocks.saveOutline.mock.calls[0];
    expect(modules[1].name).toBe("学习者改的标题");
    expect(options.editSummary).toBe("你撤回了 AI 对「AI 改的标题」的改动");
  });
});

describe("the draft material counts", () => {
  // One textbook is in use (checked/attached); the other two are only matches.
  const textbooks = [
    material("b1", { checked: true, attached: true }),
    material("b2"),
    material("b3"),
  ];

  it("the card counts the textbooks in use, not every matched candidate", async () => {
    await renderCard({ groups: [{ group: "textbook", candidates: textbooks }] });

    expect(within(card()).getByText(/2 节 · 1 本教材 · 0 个知识库/)).toBeInTheDocument();
  });

  it("the page footer counts the textbooks in use and follows a tick", async () => {
    const panel = await openPanel({ groups: [{ group: "textbook", candidates: textbooks }] });
    expect(within(panel).getByText(/2 节 · 1 本教材 · 0 个知识库/)).toBeInTheDocument();

    fireEvent.click(within(panel).getByRole("button", { name: "删除「教材 b1」" }));

    expect(within(panel).getByText(/2 节 · 0 本教材 · 0 个知识库/)).toBeInTheDocument();
  });

  it("counts a knowledge base only once it is checked", async () => {
    const groups = [
      { group: "textbook", candidates: textbooks },
      {
        group: "exercise",
        candidates: [
          material("lib1", { group: "exercise", source_kind: "knowledge_base" }),
          material("lib2", {
            group: "exercise",
            source_kind: "knowledge_base",
            checked: true,
            attached: true,
          }),
        ],
      },
    ];
    const panel = await openPanel({ groups });

    expect(within(panel).getByText(/2 节 · 1 本教材 · 1 个知识库/)).toBeInTheDocument();
  });
});

describe("the edit summary", () => {
  it("names the section the learner retitled and the one they removed", () => {
    const before = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换"),
      section("s3", "采样定理"),
      section("s4", "z 变换"),
      section("s5", "综合复习"),
    ];
    const after = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换"),
      section("s3", "采样定理与重建"),
      section("s4", "z 变换"),
    ];
    expect(CourseDraftHistory.editSummary(before, after, false, i18n.t.bind(i18n))).toBe(
      "你修改了草案：第 3 节标题，删除第 5 节",
    );
    expect(
      CourseDraftHistory.editSummary(before, after, true, i18n.t.bind(i18n)),
    ).toBe("你修改了草案：第 3 节标题，删除第 5 节，资料与知识库");
  });

  it("does not read a deletion of the first of five sections as reordering the rest", () => {
    const before = [
      section("s1", "绪论"),
      section("s2", "傅里叶变换"),
      section("s3", "采样定理"),
      section("s4", "z 变换"),
      section("s5", "综合复习"),
    ];
    const after = before.slice(1);
    expect(CourseDraftHistory.editSummary(before, after, false, i18n.t.bind(i18n))).toBe(
      "你修改了草案：删除第 1 节",
    );
  });
});

describe("the conversation's quiet draft line", () => {
  it("renders a saved edit summary and the abandoned line instead of a bubble", () => {
    render(
      <ChatMessageList
        isStreaming={false}
        onCopyAssistantMessage={vi.fn()}
        onRegenerateMessage={vi.fn()}
        messages={[
          {
            id: 1,
            role: "system",
            content: "你修改了草案：第 3 节标题，删除第 5 节",
            draftNotice: { kind: "draft_edit_summary", pathId: "path_1", version: 2 },
          },
          {
            id: 2,
            role: "system",
            content: "",
            parentMessageId: 1,
            draftNotice: { kind: "draft_abandoned", pathId: "path_1", version: 0 },
          },
        ]}
      />,
    );
    expect(screen.getByText("你修改了草案：第 3 节标题，删除第 5 节")).toBeInTheDocument();
    expect(screen.getByText("已放弃规划，未创建课程。")).toBeInTheDocument();
    expect(document.querySelectorAll('[data-draft-notice="draft_edit_summary"]')).toHaveLength(1);
  });

  it("renders the restore line with both version numbers", () => {
    render(
      <ChatMessageList
        isStreaming={false}
        onCopyAssistantMessage={vi.fn()}
        onRegenerateMessage={vi.fn()}
        messages={[
          {
            id: 1,
            role: "system",
            content: "",
            draftNotice: {
              kind: "draft_restored",
              pathId: "path_1",
              version: 3,
              restoredFrom: 1,
            },
          },
        ]}
      />,
    );
    expect(screen.getByText("你恢复了 v1，记为 v3。")).toBeInTheDocument();
    expect(document.querySelectorAll('[data-draft-notice="draft_restored"]')).toHaveLength(1);
  });
});
