// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The version list shows AI changes in colour with visually hidden words, keeps removed sections
 * under 「只看改动」, and never offers restore for the current version.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import i18n from "i18next";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ChatMessageList } from "@/features/chat/messages/ChatMessageList";
import { CourseDraftHistory } from "@/lib/course-draft-history";
import { initI18n } from "@/i18n/init";
import type { MapModule } from "@/lib/learning-api";
import {
  AT_0907, mocks, version, section, dialog, openPanel, resetCourseDraftMenuApi,
} from "./helpers/course-draft-menu";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-menu-mocks");
  return helper.withCourseDraftMenuApi(actual);
});

initI18n("zh");

beforeEach(() => resetCourseDraftMenuApi());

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
