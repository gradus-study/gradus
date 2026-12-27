// MIT-licensed project file (not derived from DeepTutor sources).
/** Course draft card and footer counts include only materials in use. */
import { fireEvent, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { initI18n } from "@/i18n/init";
import {
  material, card, renderCard, openPanel, resetCourseDraftMenuApi,
} from "./helpers/course-draft-menu";

vi.mock("@/lib/course-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/course-api")>();
  const helper = await import("./helpers/course-draft-menu-mocks");
  return helper.withCourseDraftMenuApi(actual);
});

beforeEach(() => resetCourseDraftMenuApi());
initI18n("zh");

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
