// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";
import {
  DASHBOARD_GROUPS,
  visibleGroups,
} from "../components/space/dashboard-groups";

const groups = [
  {
    label: { zh: "常规", en: "Regular" },
    items: [{ key: "a", href: "/a" }],
  },
  {
    label: { zh: "更多项目", en: "More Projects" },
    items: [{ key: "w", href: "/w", requiresCapability: "example_capability" }],
  },
] as unknown as typeof DASHBOARD_GROUPS;

test("an installed capability shows its tile", () => {
  const shown = visibleGroups(groups, (name) => name === "example_capability");

  assert.equal(shown.length, 2);
  assert.equal(shown[1].items.length, 1);
});

test("a missing capability hides its tile", () => {
  const shown = visibleGroups(groups, () => false);

  assert.equal(shown.length, 1);
  assert.equal(shown[0].label.en, "Regular");
});

test("a group emptied by the gate loses its heading too", () => {
  // Otherwise "More Projects" renders as a title with nothing under it.
  const shown = visibleGroups(groups, () => false);

  assert.ok(!shown.some((g) => g.label.en === "More Projects"));
});

test("ungated tiles are never affected by the gate", () => {
  for (const gate of [null, () => false, () => true] as const) {
    const shown = visibleGroups(groups, gate);
    assert.equal(shown[0].items[0].key, "a");
  }
});

test("gated tiles stay hidden while the probe is still in flight", () => {
  // Showing them first and removing them a moment later reads as a glitch.
  const shown = visibleGroups(groups, null);

  assert.equal(shown.length, 1);
});

test("the real dashboard has no external capability tiles", () => {
  assert.ok(DASHBOARD_GROUPS.flatMap((g) => g.items).every((i) => !i.requiresCapability));
});

test("the standalone course capability is not duplicated in Learning Space", () => {
  const dashboardItems = DASHBOARD_GROUPS.flatMap((group) => group.items);

  assert.ok(!dashboardItems.some((item) => item.href === "/learning/mastery"));
});

test("the real dashboard contains no removed projects", () => {
  const shown = visibleGroups(DASHBOARD_GROUPS, () => false);

  assert.ok(!shown.some((g) => g.label.en === "More Projects"));
  assert.ok(shown.length > 0, "the ungated groups must survive");
});
