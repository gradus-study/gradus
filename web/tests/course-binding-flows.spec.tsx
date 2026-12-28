// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Course binding behaviour (vitest) that needs a rendered component or the real chat
 * adapter. Pure helpers are in `tests/course-binding.test.ts`.
 *
 * - a bound conversation creates / joins a course with mode `correct`
 * - the course hooks never act on the previous conversation while the route loads
 * - a conversation opens in its own mode
 * - no proposal card before a successful course view (one retry)
 * - errors are translated by code and status, never the backend's raw text
 * - the upgrade card offers the existing course on 409 course_exists
 * - the upgrade card takes a late suggested name until the learner types
 * - the picker debounces search, clears a stale error, and stays open while busy
 */
import "./fixtures/academic-metadata-loaded";
import { StrictMode, useEffect } from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import i18next from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CourseBindingNotice } from "@/components/chat/home/CourseBindingNotice";
import { courseErrorMessage } from "@/components/chat/home/CourseCreateForm";
import { CoursePickerDialog } from "@/components/chat/home/CoursePickerDialog";
import {
  ChatStateAdapterProvider,
  useChatStateAdapter,
} from "@/features/chat/ChatStateAdapter";
import { useLearningMode } from "@/features/chat/learning/useLearningMode";
import { useCourseSession } from "@/hooks/useCourseSession";
import type { Proposal } from "@/lib/course-api";
import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch, type RecordedFetch } from "@/tests/helpers/boundary";

const mocks = vi.hoisted(() => ({
  replace: vi.fn(),
  push: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({
    replace: mocks.replace,
    push: mocks.push,
    refresh: vi.fn(),
    prefetch: vi.fn(),
    back: vi.fn(),
  }),
}));
vi.mock("@/core/turn/UnifiedTurnClient", () => ({
  UnifiedTurnClient: class {
    connected = true;
    connect() {}
    disconnect() {}
    setResumeState() {}
    send() {}
    sendAwaitingAck() {
      return Promise.resolve(true);
    }
  },
}));

class FakeWebSocket {
  readyState = 1;
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  onclose: ((event: { code?: number }) => void) | null = null;
  send() {}
  close() {
    this.readyState = 3;
  }
}

initI18n("zh");

const COURSE = {
  course_id: "crs_1", discipline: "math", discipline_sub: "", canonical_name: "线性代数", aliases: [],
  path_id: "path_1", path_status: "draft", kind: "multi_book", books: [], status: "active",
  origin: "user_create", revision: 1, created_at: 0, updated_at: 0, outline_prompted_at: null,
};
const NEW_COURSE = { ...COURSE, course_id: "crs_9", canonical_name: "概率论", path_id: "path_9" };

function courseError(code: string, status: number, extra: Record<string, unknown> = {}) {
  return Object.assign(new Error("raw backend developer text"), { code, status, ...extra });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

let fetchCalls: RecordedFetch[] = [];
let pendingTopicPromises: Promise<unknown>[] = [];

const handlers = {
  listCourses: (_req: RecordedFetch): Promise<Response> | Response =>
    jsonResponse({ courses: [COURSE] }),
  lookupCourse: (_req: RecordedFetch): Promise<Response> | Response =>
    jsonResponse({ exact: null, alias_hit: null, similar: [] }),
  createCourse: (_req: RecordedFetch): Promise<Response> | Response =>
    jsonResponse({ course: NEW_COURSE }),
  suggestCourseName: (_req: RecordedFetch): Promise<Response> | Response =>
    jsonResponse({ suggested_name: "", suggested_discipline: "" }),
  getCourseSession: (_sessionId: string): Promise<Response> | Response =>
    jsonResponse({
      binding: { state: "bound" },
      course: NEW_COURSE,
      proposals: [],
    }),
  putCourseBinding: (_sessionId: string, _req: RecordedFetch): Promise<Response> | Response =>
    jsonResponse({ binding: { state: "bound" } }),
  topic: (pathId: string): Promise<Response> | Response => jsonResponse(topic(pathId)),
  getSession: (_sessionId: string): Promise<Response> | Response =>
    jsonResponse({ detail: "not found" }, 404),
};

const callsFor = (method: string, matcher: string | RegExp) =>
  fetchCalls.filter((call) => {
    if (call.method !== method) return false;
    return typeof matcher === "string"
      ? call.pathname === matcher
      : matcher.test(call.pathname);
  });

beforeEach(() => {
  vi.stubGlobal("WebSocket", FakeWebSocket);
  mocks.replace.mockReset();
  mocks.push.mockReset();
  pendingTopicPromises = [];
  handlers.listCourses = () => jsonResponse({ courses: [COURSE] });
  handlers.lookupCourse = () => jsonResponse({ exact: null, alias_hit: null, similar: [] });
  handlers.createCourse = () => jsonResponse({ course: NEW_COURSE });
  handlers.suggestCourseName = () => jsonResponse({ suggested_name: "", suggested_discipline: "" });
  handlers.getCourseSession = () =>
    jsonResponse({
      binding: { state: "bound" },
      course: NEW_COURSE,
      proposals: [],
    });
  handlers.putCourseBinding = () => jsonResponse({ binding: { state: "bound" } });
  handlers.topic = (pathId) => jsonResponse(topic(pathId));
  handlers.getSession = () => jsonResponse({ detail: "not found" }, 404);

  ({ calls: fetchCalls } = stubFetch((req) => {
    if (req.pathname === "/api/courses" && req.method === "GET") {
      return handlers.listCourses(req);
    }
    if (req.pathname === "/api/courses/lookup" && req.method === "POST") {
      return handlers.lookupCourse(req);
    }
    if (req.pathname === "/api/courses" && req.method === "POST") {
      return handlers.createCourse(req);
    }
    if (req.pathname === "/api/courses/suggest-name" && req.method === "POST") {
      return handlers.suggestCourseName(req);
    }
    const courseSessionMatch = req.pathname.match(/^\/api\/courses\/sessions\/([^/]+)$/);
    if (courseSessionMatch && req.method === "GET") {
      return handlers.getCourseSession(decodeURIComponent(courseSessionMatch[1]));
    }
    if (courseSessionMatch && req.method === "PUT") {
      return handlers.putCourseBinding(decodeURIComponent(courseSessionMatch[1]), req);
    }
    if (/^\/api\/courses\/sessions\/[^/]+\/decline$/.test(req.pathname) && req.method === "POST") {
      return jsonResponse({ binding: { state: "declined" } });
    }
    if (/^\/api\/courses\/sessions\/[^/]+\/proposals\/[^/]+\/dismiss$/.test(req.pathname) && req.method === "POST") {
      return jsonResponse({ proposal: {} });
    }
    if (/^\/api\/courses\/[^/]+\/outline-prompted$/.test(req.pathname) && req.method === "POST") {
      return jsonResponse({ course: COURSE });
    }
    const topicMatch = req.pathname.match(/^\/api\/mastery-paths\/topics\/([^/]+)$/);
    if (topicMatch && req.method === "GET") {
      const response = Promise.resolve(handlers.topic(decodeURIComponent(topicMatch[1])));
      pendingTopicPromises.push(response);
      return response;
    }
    if (/^\/api\/mastery-paths\/topics\/[^/]+\/sessions$/.test(req.pathname) && req.method === "GET") {
      return jsonResponse({ sessions: [] });
    }
    if (/^\/api\/mastery-paths\/progress\/[^/]+\/events$/.test(req.pathname) && req.method === "GET") {
      return jsonResponse({ events: [] });
    }
    const sessionMatch = req.pathname.match(/^\/api\/sessions\/([^/]+)$/);
    if (sessionMatch && req.method === "GET") {
      return handlers.getSession(decodeURIComponent(sessionMatch[1]));
    }
    return undefined;
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const createForm = () => screen.getByTestId("course-create-form");

function fillCreateForm(name: string) {
  const form = createForm();
  fireEvent.change(within(form).getAllByRole("textbox")[0], { target: { value: name } });
  fireEvent.change(form.querySelector("select") as HTMLSelectElement, { target: { value: "math" } });
  return form;
}

describe("a bound conversation is corrected onto a created or joined course", () => {
  it("creates the course unattached, then corrects the binding onto it", async () => {
    render(<CoursePickerDialog open sessionId="sess_1" bindingState="bound" onClose={vi.fn()} />);
    fireEvent.submit(fillCreateForm("概率论"));
    await waitFor(() => expect(callsFor("PUT", "/api/courses/sessions/sess_1")).toHaveLength(1));
    const createIndex = fetchCalls.findIndex(
      (call) => call.method === "POST" && call.pathname === "/api/courses",
    );
    const putIndex = fetchCalls.findIndex(
      (call) => call.method === "PUT" && call.pathname === "/api/courses/sessions/sess_1",
    );
    expect(createIndex).toBeGreaterThanOrEqual(0);
    expect(createIndex).toBeLessThan(putIndex);
    const body = fetchCalls[createIndex].json();
    expect(body).toEqual(expect.objectContaining({ canonical_name: "概率论", discipline: "math" }));
    expect(body).not.toHaveProperty("session_id");
    expect(body).not.toHaveProperty("proposal_id");
    expect(fetchCalls[putIndex].json()).toEqual({ course_id: "crs_9", mode: "correct" });
    // The conversation stays on the chat page; nothing navigates.
    await waitFor(() => expect(callsFor("GET", "/api/courses/sessions/sess_1").length).toBeGreaterThan(0));
    expect(mocks.replace).not.toHaveBeenCalled();
    expect(mocks.push).not.toHaveBeenCalled();
  });

  it("joins an existing course found by the lookup with mode correct", async () => {
    handlers.lookupCourse = () => jsonResponse({ exact: COURSE, alias_hit: null, similar: [] });
    render(<CoursePickerDialog open sessionId="sess_1" bindingState="bound" onClose={vi.fn()} />);
    fireEvent.submit(fillCreateForm("线性代数"));
    fireEvent.click(await screen.findByRole("button", { name: /归入既有课程/ }));
    await waitFor(() => expect(callsFor("PUT", "/api/courses/sessions/sess_1")).toHaveLength(1));
    expect(callsFor("PUT", "/api/courses/sessions/sess_1")[0].json()).toEqual({
      course_id: "crs_1",
      mode: "correct",
    });
    expect(callsFor("POST", "/api/courses")).toHaveLength(0);
  });

  it("an unbound conversation still creates with its session (resolve)", async () => {
    render(<CoursePickerDialog open sessionId="sess_1" bindingState="pending" onClose={vi.fn()} />);
    fireEvent.submit(fillCreateForm("概率论"));
    await waitFor(() => expect(callsFor("POST", "/api/courses")).toHaveLength(1));
    expect(callsFor("POST", "/api/courses")[0].json()).toEqual(
      expect.objectContaining({ session_id: "sess_1" }),
    );
    expect(callsFor("PUT", "/api/courses/sessions/sess_1")).toHaveLength(0);
  });
});

/* ── The real adapter: the route's session vs the adapter's selected one ── */

const topic = (pathId: string) => ({
  path_id: pathId,
  path_revision: 1,
  sources: [],
  next: { knowledge_point_id: "", knowledge_point_name: "" },
  map: { complete: false, modules: [], counts: { mastered: 0, learning: 0, new: 0, total: 0 } },
});

/**
 * The course wiring of learning mode on the chat page, on the
 * real chat adapter: the route names a conversation, the page loads it, and
 * learning mode acts only once the chat state holds it.
 */
function PathCourseHarness({ sessionId }: { pathId: string; sessionId?: string }) {
  const { state, loadSession } = useChatStateAdapter();
  useEffect(() => {
    if (sessionId) loadSession(sessionId).catch(() => undefined);
  }, [loadSession, sessionId]);
  const learning = useLearningMode({
    routeSessionId: sessionId ?? null,
    sessionLoading: Boolean(sessionId && state.sessionId !== sessionId),
    submit: () => false,
  });
  return (
    <>
      <span data-testid="selected">{state.sessionId ?? "none"}</span>
      <span data-testid="course-session">{learning.courseSessionId ?? "none"}</span>
      <span data-testid="path">{state.masteryPathId ?? "none"}</span>
      <span data-testid="mode">{state.workspaceMode ?? "none"}</span>
      <span data-testid="active">{String(learning.active)}</span>
    </>
  );
}

/**
 * Lets every course-map fetch made so far land inside act. Learning mode stores
 * the map when the fetch resolves; left to resolve after the test ends, that
 * update escapes act and fails whichever test runs next.
 */
async function settleTopics() {
  await waitFor(() => expect(pendingTopicPromises.length).toBeGreaterThan(0));
  await act(async () => {
    await Promise.allSettled(pendingTopicPromises);
  });
}

const pathView = (pathId: string, sessionId?: string) => (
  <StrictMode>
    <ChatStateAdapterProvider>
      <PathCourseHarness pathId={pathId} sessionId={sessionId} />
    </ChatStateAdapterProvider>
  </StrictMode>
);

describe("no course change from the previous conversation while the route loads", () => {
  it("a stale bound session on screen is not acted on, and nothing navigates", async () => {
    handlers.topic = (pathId) => jsonResponse(topic(pathId));
    const pendingNew = deferred<Response>();
    handlers.getSession = (sessionId) =>
      sessionId === "sess_old"
        ? jsonResponse({
            session_id: "sess_old",
            messages: [],
            preferences: { workspace_mode: "mastery_path", mastery_path_id: "path_B", mastery_session_mode: "study" },
          })
        : pendingNew.promise;
    // The old conversation's course is on another path: were it acted on, the
    // conversation on screen would take that path.
    handlers.getCourseSession = () =>
      jsonResponse({
        binding: { state: "bound" },
        course: { ...COURSE, path_id: "path_C" },
        proposals: [],
      });

    const rendered = render(pathView("path_B", "sess_old"));
    await waitFor(() => expect(screen.getByTestId("course-session")).toHaveTextContent("sess_old"));
    await waitFor(() => expect(callsFor("GET", "/api/courses/sessions/sess_old").length).toBeGreaterThan(0));
    // Settled and bound: the conversation takes its course's path in place.
    await waitFor(() => expect(screen.getByTestId("path")).toHaveTextContent("path_C"));
    expect(mocks.replace).not.toHaveBeenCalled();
    const reads = callsFor("GET", /^\/api\/courses\/sessions\/[^/]+$/).length;

    // Open another conversation; it is still loading, so the adapter keeps
    // showing the previous one, which learning mode must leave alone.
    rendered.rerender(pathView("path_A", "sess_new"));
    await waitFor(() =>
      expect(callsFor("GET", "/api/sessions/sess_new").length).toBeGreaterThan(0),
    );
    expect(screen.getByTestId("selected")).toHaveTextContent("sess_old");
    expect(screen.getByTestId("course-session")).toHaveTextContent("none");
    expect(callsFor("GET", /^\/api\/courses\/sessions\/[^/]+$/).length).toBe(reads);
    expect(mocks.replace).not.toHaveBeenCalled();
    expect(mocks.push).not.toHaveBeenCalled();
    await settleTopics();
  });

  it("/chat/A → /chat: the new conversation's URL names none, and A is not taken for it", async () => {
    handlers.topic = (pathId) => jsonResponse(topic(pathId));
    handlers.getSession = () =>
      jsonResponse({
        session_id: "sess_old",
        messages: [],
        preferences: { workspace_mode: "mastery_path", mastery_path_id: "path_B", mastery_session_mode: "study" },
      });
    handlers.getCourseSession = () => jsonResponse({ binding: null, course: null, proposals: [] });
    const rendered = render(pathView("path_B", "sess_old"));
    await waitFor(() => expect(screen.getByTestId("course-session")).toHaveTextContent("sess_old"));
    // The draft is not created yet: the chat state still holds the old one.
    rendered.rerender(pathView("path_B"));
    expect(screen.getByTestId("selected")).toHaveTextContent("sess_old");
    expect(screen.getByTestId("course-session")).toHaveTextContent("none");
    await settleTopics();
  });
});

function UnfiledHarness({ sessionId }: { sessionId?: string }) {
  return <PathCourseHarness pathId="" sessionId={sessionId} />;
}

const unfiledView = (sessionId?: string) => (
  <ChatStateAdapterProvider>
    <UnfiledHarness sessionId={sessionId} />
  </ChatStateAdapterProvider>
);

describe("a conversation opens in its own mode on the chat page, never reconfigured", () => {
  it("an ordinary chat stays in normal mode", async () => {
    handlers.getSession = () =>
      jsonResponse({
        session_id: "sess_chat",
        messages: [],
        preferences: { workspace_mode: "chat", capability: "chat" },
      });
    render(unfiledView("sess_chat"));
    await waitFor(() => expect(screen.getByTestId("selected")).toHaveTextContent("sess_chat"));
    expect(screen.getByTestId("active")).toHaveTextContent("false");
    expect(screen.getByTestId("mode")).toHaveTextContent("none");
  });

  it("a conversation on a path keeps its path", async () => {
    handlers.topic = () => jsonResponse(topic("path_1"));
    handlers.getCourseSession = () => jsonResponse({ binding: null, course: null, proposals: [] });
    handlers.getSession = () =>
      jsonResponse({
        session_id: "sess_path",
        messages: [],
        preferences: { workspace_mode: "mastery_path", mastery_path_id: "path_1" },
      });
    render(unfiledView("sess_path"));
    await waitFor(() => expect(screen.getByTestId("selected")).toHaveTextContent("sess_path"));
    expect(screen.getByTestId("active")).toHaveTextContent("true");
    expect(screen.getByTestId("path")).toHaveTextContent("path_1");
    await settleTopics();
  });

  it("a pathless tutoring conversation opens in learning mode, outside a course", async () => {
    handlers.getCourseSession = () => jsonResponse({ binding: null, course: null, proposals: [] });
    handlers.getSession = () =>
      jsonResponse({
        session_id: "sess_unfiled",
        messages: [],
        preferences: { workspace_mode: "mastery_path", capability: "tm_mastery", mastery_session_mode: "study" },
      });
    render(unfiledView("sess_unfiled"));
    await waitFor(() => expect(screen.getByTestId("selected")).toHaveTextContent("sess_unfiled"));
    expect(screen.getByTestId("mode")).toHaveTextContent("mastery_path");
    expect(screen.getByTestId("active")).toHaveTextContent("true");
    expect(screen.getByTestId("path")).toHaveTextContent("none");
  });
});

function ViewHarness({ sessionId }: { sessionId: string }) {
  const { liveProposals } = useCourseSession({ sessionId, isStreaming: false });
  return <span data-testid="live">{liveProposals === null ? "unread" : "read"}</span>;
}

describe("proposal cards wait for a successful course view", () => {
  it("retries a failed read once, and stays unread when both fail", async () => {
    handlers.getCourseSession = () => Promise.reject(new TypeError("offline"));
    render(<ViewHarness sessionId="sess_1" />);
    await waitFor(
      () => expect(callsFor("GET", "/api/courses/sessions/sess_1")).toHaveLength(2),
      { timeout: 4000 },
    );
    vi.useFakeTimers();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1500);
    });
    vi.useRealTimers();
    expect(callsFor("GET", "/api/courses/sessions/sess_1")).toHaveLength(2);
    expect(screen.getByTestId("live")).toHaveTextContent("unread");
  });

  it("a successful retry makes the view readable", async () => {
    let attempts = 0;
    handlers.getCourseSession = () => {
      attempts += 1;
      if (attempts === 1) return Promise.reject(new TypeError("offline"));
      return jsonResponse({ binding: null, course: null, proposals: [] });
    };
    render(<ViewHarness sessionId="sess_1" />);
    await waitFor(() => expect(screen.getByTestId("live")).toHaveTextContent(/^read$/), { timeout: 4000 });
    expect(callsFor("GET", "/api/courses/sessions/sess_1")).toHaveLength(2);
  });
});

describe("course errors are translated by code, then by status", () => {
  const t = i18next.t.bind(i18next) as Parameters<typeof courseErrorMessage>[0];

  it("maps codes and statuses to translated sentences and never shows the backend text", () => {
    const cases: [unknown, string][] = [
      [courseError("mode_not_applicable", 422), "本对话的课程已在此期间变更。请重新加载后再试。"],
      [courseError("turn_running", 409), "导师仍在回答，请在本轮结束后再试。"],
      [courseError("http_422", 422, { message: "[{'loc': ['body']}]" }), "请检查课程名称与学科。"],
      [courseError("network_error", 0), "无法连接服务器。请检查网络连接后再试。"],
      [courseError("http_404", 404), "该建议已失效。请重新加载后再试。"],
      [courseError("http_409", 409), "课程已被修改，请刷新后重试。"],
      [courseError("suggestion_unavailable", 503), "暂时无法使用，请稍后再试。"],
      [courseError("http_500", 500), "无法更改课程。"],
      [new Error("raw backend developer text"), "无法更改课程。"],
    ];
    for (const [error, expected] of cases) {
      const message = courseErrorMessage(t, error);
      expect(message).not.toContain("raw backend");
      expect(message).not.toContain("http_");
      expect(message).toBe(expected);
    }
  });
});

const upgradeProposal = (overrides: Partial<Proposal> = {}): Proposal => ({
  schema: "deeptutor.course_proposal.v1",
  proposal_id: "prop_up",
  session_id: "sess_1",
  turn_id: "turn_1",
  binding_id: "bind_1",
  kind: "upgrade",
  status: "open",
  current: null,
  candidates: [],
  suggested_name: "",
  suggested_discipline: "",
  legacy_path_id: "path_legacy",
  fallback: false,
  ...overrides,
});

describe("the upgrade card", () => {
  it("offers the existing course on 409 course_exists and files the conversation under it", async () => {
    handlers.createCourse = () =>
      jsonResponse(
        { detail: { code: "course_exists", message: "exists", existing: COURSE } },
        409,
      );
    render(<CourseBindingNotice proposal={upgradeProposal({ suggested_name: "线性代数" })} sessionId="sess_1" />);
    fireEvent.change(screen.getAllByRole("combobox")[0], { target: { value: "math" } });
    fireEvent.click(screen.getByRole("button", { name: /升级为课程/ }));
    fireEvent.click(await screen.findByRole("button", { name: /归入既有课程/ }));
    await waitFor(() => expect(callsFor("PUT", "/api/courses/sessions/sess_1")).toHaveLength(1));
    expect(callsFor("PUT", "/api/courses/sessions/sess_1")[0].json()).toEqual({
      course_id: "crs_1",
      mode: "resolve",
      proposal_id: "prop_up",
    });
    // The course view is read back for the conversation; nothing navigates.
    await waitFor(() => expect(callsFor("GET", "/api/courses/sessions/sess_1").length).toBeGreaterThan(0));
    expect(mocks.replace).not.toHaveBeenCalled();
  });

  it("takes a late suggested name until the learner types one", async () => {
    // A proposal id of its own: the card above settled `prop_up` for this tab.
    const late = (suggested_name = "") => upgradeProposal({ proposal_id: "prop_late", suggested_name });
    const { rerender } = render(<CourseBindingNotice proposal={late()} sessionId="sess_1" />);
    const input = screen.getAllByRole("textbox")[0] as HTMLInputElement;
    expect(input.value).toBe("");
    rerender(<CourseBindingNotice proposal={late("线性代数")} sessionId="sess_1" />);
    await waitFor(() => expect(input.value).toBe("线性代数"));
    fireEvent.change(input, { target: { value: "我的线代" } });
    rerender(<CourseBindingNotice proposal={late("高等代数")} sessionId="sess_1" />);
    await act(async () => undefined);
    expect(input.value).toBe("我的线代");
  });
});

describe("the picker", () => {
  it("loads the opening list at once and debounces typing", async () => {
    render(<CoursePickerDialog open sessionId="sess_1" bindingState="none" onClose={vi.fn()} />);
    await waitFor(() => expect(callsFor("GET", "/api/courses")).toHaveLength(1));
    const search = screen.getByRole("searchbox");
    fireEvent.change(search, { target: { value: "线" } });
    fireEvent.change(search, { target: { value: "线性" } });
    expect(callsFor("GET", "/api/courses")).toHaveLength(1);
    await waitFor(() => expect(callsFor("GET", "/api/courses")).toHaveLength(2));
    expect(callsFor("GET", "/api/courses")[1].searchParams.get("q")).toBe("线性");
  });

  it("clears a failed search's error once a later search succeeds", async () => {
    let attempts = 0;
    handlers.listCourses = () => {
      attempts += 1;
      if (attempts === 1) return Promise.reject(new TypeError("offline"));
      return jsonResponse({ courses: [COURSE] });
    };
    render(<CoursePickerDialog open sessionId="sess_1" bindingState="none" onClose={vi.fn()} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("无法连接服务器");
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "线" } });
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  });

  it("Escape and the backdrop do not close it while the create form is busy", async () => {
    const lookup = deferred<Response>();
    handlers.lookupCourse = () => lookup.promise;
    const onClose = vi.fn();
    const { container } = render(
      <CoursePickerDialog open sessionId="sess_1" bindingState="none" onClose={onClose} />,
    );
    fireEvent.submit(fillCreateForm("概率论"));
    await waitFor(() => expect(callsFor("POST", "/api/courses/lookup")).toHaveLength(1));
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    fireEvent.mouseDown(container.firstElementChild as Element);
    expect(onClose).not.toHaveBeenCalled();
    await act(async () =>
      lookup.resolve(jsonResponse({ exact: null, alias_hit: null, similar: [] })),
    );
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });
});
