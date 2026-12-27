// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The My learning page's course listing, continuation, review, and empty state.
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "./fixtures/academic-metadata-loaded";
import { consumePendingPrompt } from "@/lib/pending-prompt";
import { jsonResponse } from "@/tests/helpers/boundary";
import {
  api,
  cleanupMyLearningTest,
  chat,
  filed,
  fetchCalls,
  setupMyLearningTest,
} from "@/tests/helpers/tm-my-learning-support";

vi.mock("next/navigation", () => ({
  usePathname: () => "/learning",
  useRouter: () => ({ push: api.push, replace: api.replace }),
  useParams: () => ({ courseId: api.courseParam }),
}));

const { TmLearningHome } = await import("@/features/ui-layout/tm/learning/TmLearningHome");

beforeEach(() => setupMyLearningTest());
afterEach(() => cleanupMyLearningTest());

describe("My learning page", () => {
  it("shows each course on one line and opens its page; the badge starts its review", async () => {
    render(<TmLearningHome />);
    const link = await screen.findByRole("link", { name: /Calculus/ });
    expect(link.getAttribute("href")).toBe("/learning/courses/calc");
    const row = link.closest("li")!;
    expect(within(row).getByText("41%")).toBeTruthy();
    expect(within(row).getByText("Now: Derivatives")).toBeTruthy();
    expect(await within(row).findByText("Mathematics")).toBeTruthy();
    // Planning and archived courses are not listed.
    expect(screen.queryByText("Physiology")).toBeNull();
    expect(screen.queryByText("Linear algebra")).toBeNull();
    // An idle course waits behind its toggle.
    expect(screen.queryByRole("link", { name: /Statistics/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Not studied lately (1)" }));
    expect(screen.getByRole("link", { name: /Statistics/ })).toBeTruthy();

    fireEvent.click(within(row).getByRole("button", { name: "Review Calculus: 2" }));
    expect(consumePendingPrompt("mastery_opening")).toContain("Chain rule");
    expect(api.push).toHaveBeenCalledWith("/chat?mode=learning&path=p_calc&kind=review");
  });

  it("continues the course studied last in its newest conversation; reviews start only from the badges", async () => {
    render(<TmLearningHome />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/s1"));
    expect(
      fetchCalls.some((call) => call.method === "POST" && /\/api\/courses\/[^/]+\/sessions$/.test(call.pathname)),
    ).toBe(false);
    // The only review buttons are the course rows' badges.
    expect(screen.getAllByRole("button", { name: /^Review / }).every((button) => button.closest(".tm-lrow"))).toBe(true);
    expect(screen.queryByText("Start review")).toBeNull();
  });

  it("skips the planning conversation when a newer outline sits above the study one", async () => {
    const outline = chat("plan", "Planning Calculus", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    api.sessions = [outline, ...api.sessions];
    api.map = { ...api.map, sessions: { ...api.map.sessions, plan: filed("calc") } };

    render(<TmLearningHome />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));

    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/s1"));
    expect(api.push).not.toHaveBeenCalledWith("/chat/plan");
    expect(
      fetchCalls.some((call) => call.method === "POST" && /\/api\/courses\/[^/]+\/sessions$/.test(call.pathname)),
    ).toBe(false);
  });

  it("creates a bound study conversation when the course has only a planning conversation", async () => {
    const outline = chat("plan", "Planning Calculus", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    api.sessions = [outline];
    api.map = { courses: [], sessions: { plan: filed("calc") } };

    render(<TmLearningHome />);
    fireEvent.click(await screen.findByRole("button", { name: "Continue" }));

    await waitFor(() =>
      expect(
        fetchCalls.some((call) => call.method === "POST" && call.pathname === "/api/courses/calc/sessions"),
      ).toBe(true),
    );
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/new-study"));
    expect(api.push).not.toHaveBeenCalledWith("/chat/plan");
  });

  it("asks for a single course conversation when Continue is pressed twice", async () => {
    const outline = chat("plan", "Planning Calculus", 0, {
      workspace_mode: "mastery_path",
      capability: "tm_mastery",
      mastery_session_mode: "outline",
    });
    api.sessions = [outline];
    api.map = { courses: [], sessions: { plan: filed("calc") } };
    let release!: (value: Response) => void;
    api.createLearningSessionResponse = () =>
      new Promise<Response>((resolve) => {
        release = resolve;
      });

    render(<TmLearningHome />);
    const button = await screen.findByRole("button", { name: "Continue" });
    fireEvent.click(button);
    fireEvent.click(button);

    await waitFor(() =>
      expect(
        fetchCalls.filter((call) => call.method === "POST" && call.pathname === "/api/courses/calc/sessions"),
      ).toHaveLength(1),
    );
    await act(async () => {
      release(
        jsonResponse({
          session: { id: "new-study", session_id: "new-study", title: "", created_at: 0, updated_at: 0 },
          binding: { binding_id: "b-new", state: "bound", course_id: "calc" },
        }),
      );
    });
    await waitFor(() => expect(api.push).toHaveBeenCalledWith("/chat/new-study"));
  });

  it("says so when there is no course yet", async () => {
    api.courses = [];
    render(<TmLearningHome />);
    expect(await screen.findByText("No courses yet.")).toBeTruthy();
    expect(screen.queryByText("Today")).toBeNull();
  });
});
