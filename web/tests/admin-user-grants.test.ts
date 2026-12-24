import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  ACCESS_KINDS,
  applySection,
  readSection,
  toggleSkill,
} from "../features/multi-user/grant-sections";
import type { GrantPayload } from "../features/multi-user/types";
import type { AccessSectionValues } from "../features/multi-user/grant-sections";

const readWebFile = (...parts: string[]) =>
  readFileSync(path.join(process.cwd(), ...parts), "utf8");

const adminApi = readWebFile("lib", "admin-api.ts");
const addDialog = readWebFile(
  "features",
  "multi-user",
  "components",
  "AddUserDialog.tsx",
);
const usersPage = readWebFile("app", "(admin)", "admin", "users", "page.tsx");
const en = JSON.parse(readWebFile("locales", "en", "app.json")) as Record<string, string>;
const zh = JSON.parse(readWebFile("locales", "zh", "app.json")) as Record<string, string>;

test("creation creates an ordinary account, then elevates by role", () => {
  assert.doesNotMatch(adminApi, /AccountPreset|preset/);
  assert.match(adminApi, /body: JSON\.stringify\(\{\s*username,\s*password,/);
  assert.match(adminApi, /\.\.\.\(displayName \? \{ display_name: displayName \} : \{\}\)/);
  assert.match(addDialog, /createUser\(name, password, displayName\.trim\(\)\)/);
  assert.match(addDialog, /maxLength=\{40\}/);
  assert.match(addDialog, /setUserRole\(name, "admin"\)/);
  assert.match(addDialog, /\["user", "admin"\] as const/);
  assert.match(addDialog, /aria-pressed=\{role === value\}/);
  // The preset segmented control and its column are gone from the UI.
  assert.doesNotMatch(usersPage, /Account preset/);
  assert.doesNotMatch(usersPage, /Preset: /);
  assert.doesNotMatch(addDialog, /"learner"|"custom"/);
});

test("a failed set-role leaves the account a regular user and says so", () => {
  assert.match(addDialog, /It remains a regular user/);
  assert.match(addDialog, /setRoleError/);
});

function ordinaryGrant(): GrantPayload {
  return {
    version: 2,
    user_id: "u_learner",
    models: { llm: [{ profile_id: "p1", model_ids: ["m1"], source: "admin" }] },
    knowledge_bases: [],
    skills: [],
    enabled_tools: null,
    mcp_tools: null,
    exec_enabled: null,
  };
}

test("section-only edits replace just that section", () => {
  const grant = ordinaryGrant();
  const next = applySection(grant, "skills", toggleSkill([], "alpha"));
  // The edited section changed…
  assert.deepEqual(readSection(next, "skills"), [
    { skill_id: "alpha", access: "use", source: "admin" },
  ]);
  // …every other section remains untouched.
  assert.deepEqual(next.models, grant.models);
  assert.equal(next.enabled_tools, null);
  assert.equal(next.mcp_tools, null);
  // The original grant is not mutated.
  assert.deepEqual(grant.skills, []);
});

test("every access kind edits only its own section", () => {
  const values: AccessSectionValues = {
    models: { llm: [{ profile_id: "p1", model_ids: ["m2"], source: "admin" }] },
    skills: [{ skill_id: "beta", access: "use", source: "admin" }],
    tools: ["rag"],
    mcp: ["server/tool"],
  };
  for (const kind of ACCESS_KINDS) {
    const grant = ordinaryGrant();
    const next = applySection(grant, kind, values[kind]);
    assert.deepEqual(readSection(next, kind), values[kind], kind);
    for (const other of ACCESS_KINDS) {
      if (other === kind) continue;
      assert.deepEqual(readSection(next, other), readSection(grant, other), `${kind} leaked into ${other}`);
    }
    assert.equal(next.exec_enabled, grant.exec_enabled, kind);
  }
});

test("role and access copy is present in both supported locales", () => {
  const keys = [
    "Role",
    "Administrator",
    "User",
    "Access",
    "Models",
    "Skills",
    "Partners",
    "System tools",
    "MCP tools",
    "Reset password",
    "Change role",
    "Back to users",
  ];
  for (const key of keys) {
    assert.ok(key in en, `missing English key: ${key}`);
    assert.ok(key in zh, `missing Chinese key: ${key}`);
    assert.notEqual(en[key], "");
    assert.notEqual(zh[key], "");
  }
});
