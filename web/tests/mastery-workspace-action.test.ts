// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  CHAT_CAPABILITIES,
  MASTERY_CAPABILITY_VALUE,
  VISIBLE_CHAT_CAPABILITIES,
  WORKSPACE_CHAT_CAPABILITIES,
  mergeCapabilityPresentations,
} from "../features/capabilities/presentation";

// Presentation labels are i18n keys (the English source copy). Read the
// catalog to pin what the user actually sees.
const en = JSON.parse(
  fs.readFileSync(path.resolve(process.cwd(), "locales/en/app.json"), "utf8"),
) as Record<string, string>;

const capability = (value: string) =>
  CHAT_CAPABILITIES.find((entry) => entry.value === value);

test("the study screen runs tm_mastery while retaining the legacy entry", () => {
  // The screen used to open on "Chat", which reached the tutor anyway through
  // the workspace flag. The visible label named the wrong loop, and picking
  // "Course" from the same menu was a second route to one place.
  assert.equal(MASTERY_CAPABILITY_VALUE, "tm_mastery");
  assert.ok(capability(MASTERY_CAPABILITY_VALUE));
  assert.ok(capability("mastery_path"));
  assert.equal(en[capability("mastery_path")!.label], "Course");
});

test("entering a course does not take a tool away from the learner", () => {
  const chat = capability("");
  assert.ok(chat);
  for (const value of [MASTERY_CAPABILITY_VALUE, "mastery_path"]) {
    const mastery = capability(value);
    assert.ok(mastery);
    assert.deepEqual(
      [...mastery.allowedTools].sort(),
      [...chat.allowedTools].sort(),
    );
  }
});

test("the tutor loop is reached by being in the workspace, never picked from a menu", () => {
  // Home offers actions to run on the current conversation; the tutor is not
  // one of them, it is where the Mastery screen already is. Reading's action
  // menu excludes it for the same reason.
  for (const list of [VISIBLE_CHAT_CAPABILITIES, WORKSPACE_CHAT_CAPABILITIES]) {
    assert.ok(
      !list.some((entry) => entry.value === MASTERY_CAPABILITY_VALUE),
      "tm_mastery must not appear in an action menu",
    );
    assert.ok(
      !list.some((entry) => entry.value === "mastery_path"),
      "legacy mastery_path must not appear in an action menu",
    );
  }
});

test("the catalog still resolves the tutor loop when the backend offers it", () => {
  // Excluded from the menus above, but the pinned workspace looks it up by id
  // and needs its real presentation (icon, label, tool list) — not the
  // "unknown extension" fallback.
  const [resolved] = mergeCapabilityPresentations([
    {
      id: MASTERY_CAPABILITY_VALUE,
      kind: "capability",
      available: true,
      manifest: null,
      configSchema: null,
    },
  ]);

  assert.equal(resolved.value, MASTERY_CAPABILITY_VALUE);
  assert.ok(resolved.allowedTools.includes("web_search"));
  assert.ok(resolved.allowedTools.length > 2);
});
