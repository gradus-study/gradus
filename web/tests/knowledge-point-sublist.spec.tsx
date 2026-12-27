// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The knowledge-point second level.
 *
 * The draft page opens each section into its points and keeps the optional “can do” sentence behind
 * an ⓘ hint. The course page opens the same level with one line per point, its mastery mark, and the
 * section's x/y count once; neither page disables a later section or the course's own start action.
 */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { ACADEMIC_METADATA } from "./fixtures/academic-metadata";

import { CourseDraftPanel } from "@/components/space/learning/CourseDraftPanel";
import { CourseDraftHistory } from "@/lib/course-draft-history";
import type {
  Course,
  CourseDraft,
  CourseDraftSnapshot,
  CourseDraftVersion,
} from "@/lib/course-api";
import type { CourseMap } from "@/lib/course-map-api";
import { canDoText, demoCanDoOverlay } from "@/lib/kp-can-do";
import type { MapKnowledgePoint, MapModule, MasteryTopic } from "@/lib/learning-api";
import type { SessionSummary } from "@/lib/session-api";
import { invalidateClientCache } from "@/core/client-cache";
import { knowledgePointLevel } from "@/features/ui-layout/tm/learning/my-learning";
import { initI18n } from "@/i18n/init";
import { jsonResponse, stubFetch } from "@/tests/helpers/boundary";

const api = vi.hoisted(() => ({
  courses: [] as Course[],
  map: { courses: [], sessions: {} } as CourseMap,
  sessions: [] as SessionSummary[],
  topics: [] as MasteryTopic[],
  push: vi.fn(),
  replace: vi.fn(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/learning",
  useRouter: () => ({ push: api.push, replace: api.replace }),
  useParams: () => ({ courseId: "calc" }),
}));

const { TmCourseDetail } = await import("@/features/ui-layout/tm/learning/TmCourseDetail");

initI18n("en");

const NOW = Date.UTC(2026, 10, 16, 12);
const at = (daysAgo: number) => NOW / 1000 - daysAgo * 86_400;

function point(
  id: string,
  name: string,
  extra: Partial<MapKnowledgePoint> = {},
): MapKnowledgePoint {
  return {
    id,
    name,
    type: "concept",
    prerequisite_ids: [],
    topic_source_ids: [],
    status: "new",
    mastery: 0,
    mastery_source: "",
    override_note: "",
    ...extra,
  };
}

function section(id: string, name: string, points: MapKnowledgePoint[]): MapModule {
  return {
    id,
    name,
    objective: "",
    order: 0,
    mastered: points.filter((item) => item.status === "mastered").length,
    total: points.length,
    knowledge_points: points,
  };
}

function snapshot(outline: MapModule[]): CourseDraftSnapshot {
  return {
    name: "Signals",
    outline: outline.map((module, index) => ({
      id: module.id,
      name: module.name,
      objective: module.objective,
      order: index,
      knowledge_points: module.knowledge_points.map((item) => ({
        id: item.id,
        name: item.name,
        type: item.type,
        can_do: item.can_do,
        prerequisite_ids: item.prerequisite_ids,
        topic_source_ids: item.topic_source_ids,
      })),
    })),
    sources: [],
  };
}

function version(
  number: number,
  author: "ai" | "user",
  outline: MapModule[],
): CourseDraftVersion {
  return {
    version: number,
    author,
    summary: "",
    created_at: NOW / 1000,
    current: false,
    snapshot: snapshot(outline),
  };
}

const LIMIT_LAWS = point("c1", "Limit laws", {
  can_do: "Evaluate a limit by substitution and say when that is allowed.",
});
const SQUEEZE = point("c2", "Squeeze theorem");
const CHAIN = point("d1", "Chain rule");
const PRODUCT = point("d2", "Product rule", { can_do: "Differentiate a product without expanding it." });

/** v1 AI, v2 the learner's save, v3 AI: one point reworded + one added, and a section replaced. */
function draftFixture(pathId: string): CourseDraft {
  const v1 = [
    section("s1", "Limits", [LIMIT_LAWS]),
    section("s2", "Derivatives", [CHAIN]),
  ];
  const v3 = [
    section("s1", "Limits", [
      { ...LIMIT_LAWS, can_do: "Evaluate a limit by substitution, cancellation or squeezing." },
      SQUEEZE,
    ]),
    section("s2", "Differentiation", [PRODUCT]),
  ];
  return {
    path_id: pathId,
    path_revision: 6,
    course: {
      course_id: `crs_${pathId}`,
      canonical_name: "Signals",
      discipline: "engineering",
      path_status: "designing",
      books: [],
      revision: 1,
    },
    outline: v3,
    groups: [],
    attached: [],
    ranker: "rules",
    versions: [version(1, "ai", v1), version(2, "user", v1), version(3, "ai", v3)],
    version: 3,
    user_modified: false,
  };
}

function renderDraft(pathId = "draft_a") {
  const draft = draftFixture(pathId);
  return render(
    <CourseDraftPanel
      draft={draft}
      sessionId="sess_1"
      busy={false}
      onClose={vi.fn()}
      onReload={async () => draft}
      onAbandoned={vi.fn()}
      returnFocusRef={{ current: null }}
    />,
  );
}

function liveSection(name: string): HTMLElement {
  return screen.getByDisplayValue(name).closest("li")!;
}

function toggle(name: string): HTMLElement {
  return within(liveSection(name)).getByRole("button", { name: /knowledge points/ });
}

function visualTooltip(): HTMLElement | null {
  return document.body.querySelector('[role="tooltip"].fixed');
}

function installFetchStub() {
  stubFetch((req) => {
    if (req.pathname === "/api/courses" && req.method === "GET") {
      return jsonResponse({ courses: api.courses });
    }
    if (req.pathname === "/api/courses/session-map" && req.method === "GET") {
      return jsonResponse(api.map);
    }
    if (req.pathname.startsWith("/api/courses/sessions/") && req.method === "GET") {
      return jsonResponse({ binding: null, course: null, proposals: [] });
    }
    if (req.pathname === "/api/sessions" && req.method === "GET") {
      return jsonResponse({ sessions: api.sessions });
    }
    if (req.pathname === "/api/mastery-paths/topics" && req.method === "GET") {
      return jsonResponse({ topics: api.topics });
    }
    const topicMatch = req.pathname.match(/^\/api\/mastery-paths\/topics\/([^/]+)$/);
    if (topicMatch && req.method === "GET") {
      const pathId = decodeURIComponent(topicMatch[1]);
      const found = api.topics.find((item) => item.path_id === pathId);
      return found ? jsonResponse(found) : jsonResponse({ detail: "not found" }, 404);
    }
    if (req.pathname === "/api/question-notebook/entries" && req.method === "GET") {
      return jsonResponse({ items: [], total: 0 });
    }
    return undefined;
  });
}

describe("course draft knowledge points", () => {
  beforeEach(() => {
    window.localStorage.clear();
    installFetchStub();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("starts folded and opens on Enter and Space", async () => {
    const user = userEvent.setup();
    renderDraft("draft_keys");
    const button = toggle("Limits");
    expect(button).toHaveTextContent("2 knowledge points");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Squeeze theorem")).toBeNull();

    // The sheet takes focus on open; wait for that before typing at a row button.
    await waitFor(() => expect(screen.getByRole("dialog")).toHaveFocus());
    button.focus();
    await user.keyboard("{Enter}");
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Squeeze theorem")).toBeTruthy();

    await user.keyboard(" ");
    expect(button.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("Squeeze theorem")).toBeNull();
  });

  it("puts the “can do” sentence behind ⓘ only when the point has one", async () => {
    renderDraft("draft_cando");
    fireEvent.click(toggle("Limits"));

    const withHint = screen.getByText("Limit laws").closest("li")!;
    const info = within(withHint).getByRole("button", {
      name: "What you can do: Limit laws",
    });
    fireEvent.focus(info);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(
        "Evaluate a limit by substitution, cancellation or squeezing.",
      ),
    );

    // The second point carries only a name: one line, no second paragraph, no ⓘ.
    const plain = screen.getByText("Squeeze theorem").closest("li")!;
    expect(plain.querySelectorAll("p")).toHaveLength(0);
    expect(within(plain).queryByRole("button")).toBeNull();
  });

  it("marks knowledge points added, changed and written over the learner's section", () => {
    renderDraft("draft_marks");
    fireEvent.click(toggle("Limits"));
    const added = screen.getByText("Squeeze theorem").closest("li")!;
    const changed = screen.getByText("Limit laws").closest("li")!;
    expect(added.className).not.toContain("bg-[var(--success-surface)]");
    expect(added.querySelector(".draft-mark-stripe")?.className).toContain(
      "bg-[var(--success)]",
    );
    expect(within(added).getByText("Added knowledge point")).toBeTruthy();
    expect(changed.className).not.toContain("bg-[var(--warning-surface)]");
    expect(changed.querySelector(".draft-mark-stripe")?.className).toContain(
      "bg-[var(--warning)]",
    );
    expect(within(changed).getByText("AI changed a knowledge point")).toBeTruthy();

    fireEvent.click(toggle("Differentiation"));
    const overridden = screen.getByText("Product rule").closest("li")!;
    expect(overridden.querySelector(".draft-mark-stripe")?.className).toContain(
      "bg-[var(--warning)]",
    );
    expect(within(overridden).getByText("AI replaced this knowledge point")).toBeTruthy();
  });

  it("keeps a section whose only change is a knowledge point under “Only changes”, open", () => {
    renderDraft("draft_only");
    fireEvent.click(screen.getByRole("button", { name: "Only changes" }));
    expect(toggle("Limits").getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Squeeze theorem")).toBeTruthy();
  });

  it("remembers an open section across a reload", () => {
    const first = renderDraft("draft_remember");
    fireEvent.click(toggle("Limits"));
    expect(toggle("Limits").getAttribute("aria-expanded")).toBe("true");
    first.unmount();

    renderDraft("draft_remember");
    const reopened = toggle("Limits");
    expect(reopened.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("Squeeze theorem")).toBeTruthy();
  });

  it("shows the section's row actions only with hover, focus, or touch", () => {
    renderDraft("draft_actions");
    const row = liveSection("Differentiation");
    const handle = within(row).getByRole("button", { name: "Reorder “Differentiation”" });
    const remove = within(row).getByRole("button", { name: "Remove “Differentiation”" });
    for (const control of [handle, remove]) {
      expect(control.className).toContain("group-hover:opacity-100");
      expect(control.className).toContain("group-focus-within:opacity-100");
      expect(control.className).toContain("[@media(hover:none)]:opacity-100");
    }
    const restore = within(row).getByRole("button", { name: /Restore your version/ });
    expect(restore.parentElement?.className).toContain("group-hover:opacity-100");
    expect(restore.parentElement?.className).toContain("[@media(hover:none)]:opacity-100");
  });

  it("diffs knowledge points against the learner's own saved section", () => {
    const draft = draftFixture("draft_pure");
    const changes = CourseDraftHistory.knowledgePointChanges(draft);
    expect(changes.get("s1")?.map((item) => [item.name, item.kind])).toEqual([
      ["Limit laws", "chg"],
      ["Squeeze theorem", "add"],
    ]);
    expect(changes.get("s2")?.map((item) => [item.name, item.kind])).toEqual([
      ["Product rule", "over"],
    ]);
  });
});

function course(): Course {
  return {
    course_id: "calc",
    discipline: "math",
    discipline_sub: "",
    canonical_name: "Calculus",
    aliases: [],
    path_id: "p_calc",
    path_status: "final",
    kind: "multi_book",
    books: [],
    status: "active",
    origin: "user_create",
    revision: 3,
    created_at: at(60),
    updated_at: at(60),
    outline_prompted_at: null,
  };
}

function topic(): MasteryTopic {
  const modules = [
    section("m1", "Limits", [
      point("k1", "Limit laws", {
        status: "mastered",
        mastery: 1,
        mastery_source: "system",
      }),
      point("k2", "Squeeze theorem"),
    ]),
    section("m2", "Derivatives", [
      point("k3", "Chain rule", {
        status: "learning",
        mastery: 0.4,
        can_do: "Differentiate a composite function in the right order.",
      }),
      point("k4", "Product rule", { status: "mastered", mastery: 1, mastery_source: "learner" }),
    ]),
    section("m3", "Integrals", [point("k5", "Definite integrals")]),
  ];
  return {
    path_id: "p_calc",
    name: "p_calc",
    metadata: {
      path_id: "p_calc",
      goal: "",
      description: "",
      emoji: "",
      map_seed: 0,
      status: "active",
      created_at: 0,
      updated_at: 0,
    },
    sources: [],
    path_revision: 1,
    next: { knowledge_point_id: "k3" } as MasteryTopic["next"],
    map: {
      name: "p_calc",
      counts: { mastered: 2, learning: 1, new: 2, total: 5 },
      due_reviews: 0,
      complete: false,
      modules,
    },
    reviews: [],
    learner_profile: null,
    session_count: 0,
    updated_at: 0,
  } as MasteryTopic;
}

describe("course page knowledge points", () => {
  beforeEach(() => {
    window.localStorage.clear();
    invalidateClientCache("sessions:");
    api.courses = [course()];
    api.topics = [topic()];
    api.map = { courses: [], sessions: {} };
    api.sessions = [];
    installFetchStub();
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("opens a section with Enter and keeps each point to one line plus its ⓘ hint", async () => {
    const user = userEvent.setup();
    render(<TmCourseDetail courseId="calc" />);
    expect(await screen.findByRole("heading", { level: 1, name: /Calculus/ })).toBeTruthy();

    const derivatives = screen.getByRole("button", { name: /Derivatives/ });
    expect(within(derivatives).getByText("1/2 mastered")).toBeTruthy();
    expect(
      within(screen.getByRole("button", { name: /Integrals/ })).getByText("0/1 mastered"),
    ).toBeTruthy();
    expect(screen.queryByText("Chain rule")).toBeNull();
    const button = derivatives;
    expect(button.getAttribute("aria-expanded")).toBe("false");
    button.focus();
    await user.keyboard("{Enter}");
    expect(button.getAttribute("aria-expanded")).toBe("true");

    const chain = screen.getByText("Chain rule").closest("li")!;
    expect(within(chain).queryByText("40%")).toBeNull();
    expect(within(chain).queryByText("Not yet mastered")).toBeNull();
    expect(chain.querySelectorAll(".tm-kp-name")).toHaveLength(1);
    const info = within(chain).getByRole("button", { name: "What you can do: Chain rule" });
    fireEvent.focus(info);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent(
        "Differentiate a composite function in the right order.",
      ),
    );

    const product = screen.getByText("Product rule").closest("li")!;
    expect(within(product).queryByText("Mastered")).toBeNull();
    expect(within(product).queryByRole("button")).toBeNull();
  });

  it("never disables a later section or the start action for an unmastered point", async () => {
    render(<TmCourseDetail courseId="calc" />);
    await screen.findByRole("heading", { level: 1, name: /Calculus/ });
    const toggles = [
      screen.getByRole("button", { name: /Limits/ }),
      screen.getByRole("button", { name: /Derivatives/ }),
      screen.getByRole("button", { name: /Integrals/ }),
    ];
    for (const item of toggles) expect(item).toBeEnabled();
    expect(screen.getByRole("button", { name: "Start learning" })).toBeEnabled();
  });

  it("shows a demo sentence from the build-time env bridge when the API has none", async () => {
    vi.stubEnv(
      "NEXT_PUBLIC_KP_CAN_DO_DEMO",
      JSON.stringify({ k2: "Say when the squeeze theorem applies." }),
    );
    render(<TmCourseDetail courseId="calc" />);
    await screen.findByRole("heading", { level: 1, name: /Calculus/ });
    const limits = screen.getByRole("button", { name: /Limits/ });
    await userEvent.setup().click(limits);
    expect(limits).toHaveAttribute("aria-expanded", "true");
    const squeeze = (await screen.findByText("Squeeze theorem")).closest("li")!;
    const info = within(squeeze).getByRole("button", {
      name: "What you can do: Squeeze theorem",
    });
    fireEvent.focus(info);
    await waitFor(() =>
      expect(visualTooltip()).toHaveTextContent("Say when the squeeze theorem applies."),
    );
  });
});

describe("demo can-do bridge", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("is inert when NEXT_PUBLIC_KP_CAN_DO_DEMO is not set", () => {
    expect(demoCanDoOverlay()).toEqual({});
    expect(canDoText({ id: "k2" }, demoCanDoOverlay())).toBe("");
  });

  it("merges the demo sentences, with the API field still winning", () => {
    vi.stubEnv("NEXT_PUBLIC_KP_CAN_DO_DEMO", JSON.stringify({ k2: "  Say why it converges.  " }));
    expect(demoCanDoOverlay()).toEqual({ k2: "Say why it converges." });
    expect(canDoText({ id: "k2" }, demoCanDoOverlay())).toBe("Say why it converges.");
    expect(canDoText({ id: "k2", can_do: "From the API." }, demoCanDoOverlay())).toBe(
      "From the API.",
    );
    // A point the demo says nothing about still renders its name alone.
    expect(canDoText({ id: "k4" }, demoCanDoOverlay())).toBe("");
  });

  it("ignores a value that is not a JSON object", () => {
    vi.stubEnv("NEXT_PUBLIC_KP_CAN_DO_DEMO", "{oops");
    expect(demoCanDoOverlay()).toEqual({});
    vi.stubEnv("NEXT_PUBLIC_KP_CAN_DO_DEMO", JSON.stringify(["k2"]));
    expect(demoCanDoOverlay()).toEqual({});
  });
});

describe("knowledgePointLevel", () => {
  it("puts a point on the section's 0–3 scale", () => {
    const thresholds = ACADEMIC_METADATA.mastery_thresholds;
    expect(knowledgePointLevel(point("a", "A"), thresholds)).toBe(0);
    expect(knowledgePointLevel(point("b", "B", { status: "learning", mastery: 0.2 }), thresholds)).toBe(1);
    expect(knowledgePointLevel(point("c", "C", { status: "learning", mastery: 0.6 }), thresholds)).toBe(2);
    expect(knowledgePointLevel(point("d", "D", { status: "mastered", mastery: 1 }), thresholds)).toBe(3);
  });
});
