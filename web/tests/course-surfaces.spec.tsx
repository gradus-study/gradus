// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The header course entry and the course cards inside
 * ChatMessageList (one card per proposal, on its latest message, hidden once settled server-side).
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";

import { CourseHeaderEntry } from "@/components/chat/home/CourseHeaderEntry";
import { TopicCourseStep } from "@/components/space/learning/TopicCourseStep";
import { ChatMessageList } from "@/features/chat/messages";
import type { StreamEvent } from "@/features/chat/model/protocol";
import { initI18n } from "@/i18n/init";
import { writeStoredUiLayout } from "@/lib/ui-layout";

const api = vi.hoisted(() => ({
  listCourses: vi.fn(),
  lookupCourse: vi.fn(),
  createCourse: vi.fn(),
  suggestCourseName: vi.fn(),
  getCourseSession: vi.fn(),
  putCourseBinding: vi.fn(),
  declineCourse: vi.fn(),
  dismissCourseProposal: vi.fn(),
  markCourseOutlinePrompted: vi.fn(),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn(), prefetch: vi.fn(), back: vi.fn() }),
}));
vi.mock("@/lib/course-api", () => api);

initI18n("zh");

const COURSE = {
  course_id: "crs_1", discipline: "math", discipline_sub: "", canonical_name: "线性代数", aliases: [],
  path_id: "path_1", path_status: "draft", kind: "multi_book", books: [], status: "active",
  origin: "user_create", revision: 1, created_at: 0, updated_at: 0, outline_prompted_at: null,
};
const BINDING = {
  binding_id: "bind_1", session_id: "sess_1", course_id: "crs_1", state: "bound" as const, source: "jev_auto",
  confirmed: false, origin_turn_id: "turn_1", created_at: 0, resolved_at: null, ended_at: null,
};

beforeEach(() => {
  // These cover the classic and modern header entry; the Gradus course chip has
  // its own tests (tests/tm-chat-course-chip.spec.tsx).
  writeStoredUiLayout("classic");
  api.listCourses.mockResolvedValue({ courses: [COURSE] });
});

describe("header course entry", () => {
  it("an unfiled conversation reads 未归入课程 · 选择 and opens the picker", async () => {
    render(<CourseHeaderEntry sessionId="sess_1" view={{ binding: null, course: null, proposals: [] }} />);
    const entry = screen.getByRole("button", { name: /未归入课程 · 选择/ });
    await userEvent.click(entry);
    await waitFor(() => expect(api.listCourses).toHaveBeenCalled());
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
  });

  it("a bound conversation shows its course name", () => {
    render(<CourseHeaderEntry sessionId="sess_1" view={{ binding: BINDING, course: COURSE, proposals: [] }} />);
    expect(screen.getByRole("button", { name: /线性代数/ })).toBeEnabled();
  });

  it("is present but disabled before the conversation exists and while a turn streams", () => {
    const { rerender } = render(<CourseHeaderEntry sessionId={null} view={null} />);
    expect(screen.getByRole("button", { name: /未归入课程 · 选择/ })).toBeDisabled();
    rerender(<CourseHeaderEntry sessionId="sess_1" view={null} disabled />);
    expect(screen.getByRole("button", { name: /未归入课程 · 选择/ })).toBeDisabled();
  });
});

const proposalEvent = (proposalId: string, status = "open"): StreamEvent => ({
  type: "progress", source: "tm_course", stage: "course_binding", content: "",
  metadata: {
    tm_course_proposal: {
      schema: "deeptutor.course_proposal.v1", proposal_id: proposalId, session_id: "sess_1", turn_id: "turn_1",
      binding_id: "bind_1", kind: "shift", status,
      current: { course_id: "crs_old", canonical_name: "概率论", discipline: "math" },
      candidates: [{ course_id: "crs_1", canonical_name: "线性代数", discipline: "math", p: 0.9 }],
      suggested_name: "", suggested_discipline: "", legacy_path_id: "", fallback: false,
    },
  },
  session_id: "sess_1", turn_id: "turn_1", seq: 1, timestamp: 0,
});

function list(live?: Record<string, { status: "dismissed" }> | null) {
  const messages = [
    { id: 1, role: "user" as const, content: "特征值", parentMessageId: null },
    { id: 2, role: "assistant" as const, content: "答案一", parentMessageId: 1, capability: "tm_mastery",
      events: [proposalEvent("prop_shift")] },
    { id: 3, role: "user" as const, content: "再问", parentMessageId: 2 },
    { id: 4, role: "assistant" as const, content: "答案二", parentMessageId: 3, capability: "tm_mastery",
      events: [proposalEvent("prop_shift")] },
  ];
  return (
    <ChatMessageList
      messages={messages}
      isStreaming={false}
      sessionId="sess_1"
      onCopyAssistantMessage={async () => undefined}
      onRegenerateMessage={() => undefined}
      courseProposalLive={live === undefined ? {} : live}
    />
  );
}

describe("course cards in the message list", () => {
  it("renders a re-issued proposal once, on its latest message", async () => {
    render(list());
    const cards = await screen.findAllByText("这个问题似乎属于《线性代数》，切换？");
    expect(cards).toHaveLength(1);
    const row = cards[0].closest("[data-chat-message-id]");
    expect(row?.getAttribute("data-chat-message-id")).toBe("4");
  });

  it("draws no card before the server's record has been read", async () => {
    render(list(null));
    await screen.findByText("答案二");
    expect(screen.queryByText("这个问题似乎属于《线性代数》，切换？")).not.toBeInTheDocument();
  });

  it("hides a proposal the server already settled", async () => {
    render(list({ prop_shift: { status: "dismissed" } }));
    await screen.findByText("答案二");
    expect(screen.queryByText("这个问题似乎属于《线性代数》，切换？")).not.toBeInTheDocument();
  });
});

describe("topic wizard: an existing course", () => {
  const NOTICE = "该课程已有学习路径，将打开现有路径；本次填写的目标与材料不会合并。";

  it("warns before confirming that the entered goal and materials are not merged", async () => {
    const { rerender } = render(
      <TopicCourseStep choice={{ kind: "existing", course: COURSE }} hasInput onChange={vi.fn()} />,
    );
    await screen.findByRole("button", { name: /线性代数/ });
    expect(screen.getByRole("status")).toHaveTextContent(NOTICE);
    rerender(<TopicCourseStep choice={{ kind: "existing", course: COURSE }} hasInput={false} onChange={vi.fn()} />);
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();
  });

  it("says nothing until a course is picked", async () => {
    render(<TopicCourseStep choice={{ kind: "existing", course: null }} hasInput onChange={vi.fn()} />);
    await screen.findByRole("button", { name: /线性代数/ });
    expect(screen.queryByText(NOTICE)).not.toBeInTheDocument();
  });
});
