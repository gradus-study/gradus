// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import test from "node:test";

import {
  isMasteryCapability,
  LEGACY_MASTERY_CAPABILITY_VALUE,
  MASTERY_CAPABILITY_VALUE,
  TM_MASTERY_CAPABILITY_VALUE,
} from "@/core/turn/mastery-capability";

test("the active mastery capability is tm_mastery while the legacy id remains", () => {
  assert.equal(TM_MASTERY_CAPABILITY_VALUE, "tm_mastery");
  assert.equal(MASTERY_CAPABILITY_VALUE, "tm_mastery");
  assert.equal(LEGACY_MASTERY_CAPABILITY_VALUE, "mastery_path");
  assert.equal(isMasteryCapability("tm_mastery"), true);
  assert.equal(isMasteryCapability("mastery_path"), true);
});

test("the helper does not absorb workspace or domain identifiers", () => {
  for (const value of [
    "",
    undefined,
    null,
    "chat",
    "mastery",
    "mastery_path_id",
    "retired_capability",
    "tm_mastery_extra",
  ]) {
    assert.equal(isMasteryCapability(value), false, String(value));
  }
});
