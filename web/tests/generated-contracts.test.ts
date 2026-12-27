// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const generatedRoot = path.resolve(process.cwd(), "contracts", "generated");

test("generated turn protocol covers the complete v8 lifecycle", () => {
  const source = fs.readFileSync(
    path.join(generatedRoot, "turn-protocol.ts"),
    "utf8",
  );

  for (const value of [
    "queued",
    "running",
    "waiting_input",
    "recovering",
    "completed",
    "failed",
    "cancelled",
    "wait_for_input",
    "worker_lost",
    "protocol_version",
    "minimum_web_protocol_version",
  ]) {
    assert.match(source, new RegExp(value));
  }
  assert.match(source, /export type ProtocolVersion = "9\.0"/);
  assert.doesNotMatch(source, /consult_partner_id|partner_discussion_group_id|partner_group_references/);
  assert.doesNotMatch(source, /note_document_id|note_generation|NoteGeneration/);
  assert.doesNotMatch(source, /answer_by|subagent_consult_budget/);
});

test("generated OpenAPI types expose backend-owned browser models", () => {
  const source = fs.readFileSync(path.join(generatedRoot, "api.ts"), "utf8");

  for (const value of [
    "TurnRequest",
    "RuntimeStatus",
    "SessionSummary",
    "ErrorEnvelope",
  ]) {
    assert.match(source, new RegExp(value));
  }
});
