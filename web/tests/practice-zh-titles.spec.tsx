// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The Chinese card titles are exactly 单选题 / 多选题 / 填空题, and anything
 * that is none of those keeps the neutral 题目.
 */
import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

import { PracticeSession } from "@/components/learning/practice/PracticeSession";
import { initI18n } from "@/i18n/init";
import * as api from "@/lib/practice-api";
import type { NotebookEntry } from "@/lib/notebook-api";

vi.mock("next/dynamic", () => ({
  default:
    () =>
    ({ content }: { content: string }) => <div>{content}</div>,
}));
vi.mock("@/lib/practice-api", async importOriginal => ({
  ...(await importOriginal<typeof api>()),
  getPracticeQuestion: vi.fn(),
}));

initI18n("zh");

const cards: Record<number, Partial<NotebookEntry>> = {
  1: { question: "第一题", question_type: "single_choice", options: { A: "甲", B: "乙" } },
  2: { question: "第二题", question_type: "multi_choice", options: { A: "甲", B: "乙" } },
  3: { question: "第三题", question_type: "fill_in_blank", options: {} },
  4: { question: "第四题", question_type: "short_answer", options: {} },
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.getPracticeQuestion).mockImplementation(async (id: number) => ({
    entry: {
      id,
      session_id: "lesson",
      session_title: "课程",
      turn_id: "",
      question_id: `q${id}`,
      difficulty: "",
      user_answer: "",
      source: "deep_question",
      material_id: "",
      material_title: "",
      section_id: "",
      section_title: "",
      score_trend: "new",
      is_correct: false,
      resolved: false,
      bookmarked: false,
      followup_session_id: "",
      created_at: 100,
      updated_at: 100,
      ...cards[id],
    } as NotebookEntry,
    state: { version: 1, review_count: 0, is_mistake: false, due_at: 100 },
  }));
});

it("titles the cards 单选题 / 多选题 / 填空题, with 题目 for other types", async () => {
  render(<PracticeSession ids={[1, 2, 3, 4]} onClose={vi.fn()} />);

  const titles = ["单选题", "多选题", "填空题", "题目"];
  for (const title of titles) {
    expect(await screen.findByText(title)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "暂时跳过" }));
  }

  expect(await screen.findByRole("heading", { name: "本组练习已完成" })).toBeVisible();
  const results = screen.getByRole("list", { name: "逐题结果" });
  const rows = within(results).getAllByRole("listitem");
  expect(rows).toHaveLength(4);
  titles.forEach((title, position) => {
    expect(within(rows[position]).getByText(title)).toBeVisible();
  });
});
