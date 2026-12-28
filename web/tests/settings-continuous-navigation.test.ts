// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";
import {
  settingsAnchorHref,
  storagePathFor,
  SETTINGS_CATEGORIES,
} from "../features/settings/navigation/settings-nav";
import {
  legacySettingsDestination,
  visibleSettingsPages,
  settingsPageFamily,
} from "../features/settings/navigation/settings-pages";
import { ADMIN_PAGE_GROUPS } from "../features/admin/navigation/admin-pages";

const admin = {
  resolved: true,
  hideAdminOnly: false,
};

test("legacy settings bookmarks resolve to independent pages, preserving profile links", () => {
  assert.equal(legacySettingsDestination("", ""), "/settings/general");
  assert.equal(legacySettingsDestination("#overview", ""), "/settings/general");
  assert.equal(legacySettingsDestination("#document-parsing", ""), "/settings/general");
  assert.equal(
    legacySettingsDestination("#llm?profile=old%20id", ""),
    "/settings/llm?profile=old+id",
  );
  assert.equal(
    legacySettingsDestination("#llm", "?profile=old-id"),
    "/settings/llm?profile=old-id",
  );
  assert.equal(legacySettingsDestination("#%invalid", ""), "/settings/general");
  for (const category of SETTINGS_CATEGORIES) {
    for (const leaf of category.children ?? [category]) {
      assert.equal(
        legacySettingsDestination(`#${leaf.key}`, ""),
        settingsAnchorHref(leaf.key),
      );
    }
  }
});

test("every admin configuration page is reachable through the admin panel groups", () => {
  const reachable = new Set(
    ADMIN_PAGE_GROUPS.flatMap(group =>
      group.entries.flatMap(entry => settingsPageFamily(entry.key)),
    ),
  );
  // These pages belong to the user settings rail (or are user deep links),
  // not the admin panel.
  const userOwned = new Set([
    "general",
    "appearance",
    "about",
    "archive",
    "knowledge",
  ]);
  for (const page of visibleSettingsPages({
    ...admin,
  })) {
    if (userOwned.has(page.key)) continue;
    assert.ok(reachable.has(page.key), page.key);
  }
});

test("the admin panel groups keep their order and members", () => {
  assert.deepEqual(
    ADMIN_PAGE_GROUPS.map(group => group.label.zh),
    ["用户与内容", "模型与服务", "学习与对话", "功能与集成", "系统"],
  );
  assert.deepEqual(
    ADMIN_PAGE_GROUPS.map(group => group.entries.map(entry => entry.key)),
    [
      ["users", "question-sources"],
      ["connections", "llm", "task-models", "embedding", "search", "voice", "document-parsing"],
      ["attachments"],
      ["tools", "capabilities", "agent-claude-code"],
      ["workspace", "data-migration", "usage", "network", "status"],
    ],
  );
});

test("admin-only pages stay hidden from ordinary settings navigation", () => {
  const keys = visibleSettingsPages({
    ...admin,
    hideAdminOnly: true,
  }).map(page => page.key);
  assert.ok(!keys.includes("attachments"));
  assert.ok(!keys.includes("agent-codex"));
});

test("settings routes expose their configuration storage destinations", () => {
  assert.equal(storagePathFor("/settings/workspace"), "data/user/.runtime/workspaces.sqlite3");
  for (const [key, file] of Object.entries({
    network: "system.json",
    connections: "model_catalog.json",
    llm: "model_catalog.json",
    "task-models": "model_catalog.json",
    embedding: "model_catalog.json",
    knowledge: "document_parsing.json",
    general: "interface.json",
    "agent-codex": "subagent.json",
  }))
    assert.equal(
      storagePathFor(`/settings/${key}`),
      `data/user/settings/${file}`,
    );
  assert.equal(
    storagePathFor("/settings", "network"),
    "data/user/settings/system.json",
  );
  assert.equal(storagePathFor("/settings/about"), null);
});


test("voice settings keep one canonical destination", () => {
  const keys = visibleSettingsPages(admin).map(page => page.key);
  assert.ok(keys.includes("voice"));
  assert.equal(settingsAnchorHref("voice"), "/settings/voice");
  assert.equal(
    legacySettingsDestination("#voice", "?profile=saved"),
    "/settings/voice?profile=saved",
  );
  assert.equal(storagePathFor("/settings/voice"), "data/user/settings/model_catalog.json");
  for (const key of ["tts", "stt"]) {
    assert.equal(legacySettingsDestination(`#${key}`, ""), "/settings/general");
  }
});
