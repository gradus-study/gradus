// Modified by the Gradus project, 2026.
import test from "node:test";
import assert from "node:assert/strict";

import { knowledgeEngineGroup } from "../lib/knowledge-engine-group";

test("knowledge engines: built-in providers stay in their expected deployment group", () => {
  for (const id of ["cheap_first", "graphrag", "lightrag"]) {
    assert.equal(knowledgeEngineGroup({ id }), "local", id);
  }

  assert.equal(knowledgeEngineGroup({ id: "lightrag-server" }), "server");

  assert.equal(knowledgeEngineGroup({ id: "ima" }), "cloud");
});

test("knowledge engines: unknown providers fall back to their credential requirement", () => {
  assert.equal(
    knowledgeEngineGroup({ id: "future-hosted", requires_api_key: true }),
    "cloud",
  );
  assert.equal(knowledgeEngineGroup({ id: "future-local" }), "local");
});
