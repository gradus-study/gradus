// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import test from "node:test";

import {
  groupReadinessRows,
  isProminentReadinessRow,
  readinessRowHref,
  readinessRowSeverity,
  summarizeReadinessRows,
  type SettingsReadinessRow,
} from "../lib/settings-readiness";

function row(
  id: string,
  section: string,
  state: SettingsReadinessRow["state"],
  required = false,
): SettingsReadinessRow {
  return {
    id,
    section,
    state,
    required,
    label: id,
    detail_code: "test",
    enabled: state === "enabled_verified",
    available: state !== "unavailable",
    configured: state === "enabled_verified",
    verified: state === "enabled_verified",
  };
}

test("readiness summary always contains all five states", () => {
  const summary = summarizeReadinessRows([
    row("catalog.llm", "catalog", "enabled_verified"),
    row("tool.search", "tools", "misconfigured"),
  ]);

  assert.deepEqual(summary, {
    enabled_verified: 1,
    available_disabled: 0,
    unavailable: 0,
    misconfigured: 1,
    not_selected: 0,
  });
});

test("readiness sections read in declared order, unknown sections last", () => {
  const groups = groupReadinessRows([
    row("plugin.a", "plugins", "enabled_verified"),
    row("catalog.llm", "catalog", "enabled_verified"),
  ]);

  assert.deepEqual(
    groups.map(([section, rows]) => [section, rows.map(item => item.id)]),
    [
      ["catalog", ["catalog.llm"]],
      ["plugins", ["plugin.a"]],
    ],
  );
});

test("an optional capability nobody set up is not a problem", () => {
  // The whole point of the panel: a fresh install ships with no video model
  // and its tool still on, and that must not read as something to fix.
  assert.equal(
    readinessRowSeverity(row("catalog.stt", "catalog", "not_selected")),
    null,
  );
  assert.equal(
    readinessRowSeverity(row("tool.rag", "tools", "unavailable")),
    null,
  );

  // A required capability that cannot run blocks; a selection that broke warns.
  assert.equal(
    readinessRowSeverity(row("catalog.llm", "catalog", "not_selected", true)),
    "blocker",
  );
});

test("only running and troubled rows stay unfolded", () => {
  assert.equal(
    isProminentReadinessRow(row("catalog.llm", "catalog", "enabled_verified")),
    true,
  );
  assert.equal(
    isProminentReadinessRow(row("catalog.stt", "catalog", "not_selected")),
    false,
  );
});

test("rows link to the page that owns them", () => {
  // The task catalog is its own page now, not a section of the model page.
  assert.equal(readinessRowHref("catalog.task"), "/settings/task-models");
  assert.equal(readinessRowHref("catalog.llm"), "/settings/llm");
  assert.equal(readinessRowHref("tool.rag"), "/settings/tools");
  assert.equal(
    readinessRowHref("runtime.coordination.redis"),
    "/settings/network",
  );
  assert.equal(readinessRowHref("knowledge.0"), "/knowledge-bases");
});
