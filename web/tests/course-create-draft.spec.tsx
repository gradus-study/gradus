// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The draft card's outline helpers and the simplified
 * creation dialog (course name optional, five disciplines, no materials step).
 */
import { render, screen } from "@testing-library/react";
import "./fixtures/academic-metadata-loaded";
import { describe, expect, it, vi } from "vitest";

import {
  moveItem,
  newSection,
  outlineToMap,
} from "@/components/space/learning/CourseDraftCard";
import {
  CreateTopicWizard,
  provisionalCourseName,
} from "@/components/space/learning/CreateTopicWizard";
import type { MapModule } from "@/lib/learning-api";

function module(id: string, points: [string, string[]][]): MapModule {
  return {
    id,
    name: `Module ${id}`,
    objective: `Objective ${id}`,
    order: 0,
    mastered: 0,
    total: points.length,
    knowledge_points: points.map(([kp, prerequisites]) => ({
      id: kp,
      name: `Point ${kp}`,
      type: "concept",
      prerequisite_ids: prerequisites,
      topic_source_ids: ["src"],
      status: "new",
      mastery: 0,
      mastery_source: "",
      override_note: "",
    })),
  };
}

describe("draft card outline helpers", () => {
  it("keeps ids, objectives and sources, and drops prerequisites on removed points", () => {
    const outline = [module("m1", [["a", []]]), module("m2", [["b", ["a", "gone"]]])];
    const [first, second] = outlineToMap(outline);
    expect(first.id).toBe("m1");
    expect(first.objective).toBe("Objective m1");
    expect(second.knowledge_points[0]).toMatchObject({
      id: "b",
      module_id: "m2",
      prerequisite_ids: ["a"],
      topic_source_ids: ["src"],
    });
    expect(outlineToMap([outline[1]])[0].knowledge_points[0].prerequisite_ids).toEqual([]);
  });

  it("moves an item and ignores out-of-range moves", () => {
    expect(moveItem([1, 2, 3], 2, 0)).toEqual([3, 1, 2]);
    expect(moveItem([1, 2, 3], 0, 5)).toEqual([1, 2, 3]);
  });

  it("adds a new section without ids so the server mints them", () => {
    const section = newSection("Eigenvalues");
    expect(section.id).toBe("");
    expect(section.knowledge_points).toHaveLength(1);
    expect(section.knowledge_points[0].id).toBe("");
  });
});

describe("creation dialog", () => {
  it("derives a course name from the goal when none is typed", () => {
    expect(provisionalCourseName("Pass the signals exam. Focus on stability")).toBe(
      "Pass the signals exam",
    );
    expect(provisionalCourseName("x".repeat(100))).toHaveLength(80);
  });

  it("offers name, course switch, the five disciplines and a goal, and no materials step", async () => {
    render(
      <CreateTopicWizard
        onClose={vi.fn()}
        onCreated={vi.fn()}
        onOpenCourse={vi.fn()}
        returnFocusRef={{ current: null }}
      />,
    );
    expect(screen.getByRole("switch")).toHaveAttribute("aria-checked", "true");
    await screen.findByRole("option", { name: "Mathematics" });
    const options = screen
      .getAllByRole("option")
      .map((option) => option.getAttribute("value"))
      .filter(Boolean);
    expect(options).toEqual(["math", "physics", "cs", "engineering", "medical"]);
    expect(screen.queryByText(/materials/i)).toBeNull();
    expect(screen.getByRole("button", { name: /Start planning the course/ })).toBeDisabled();
  });
});
