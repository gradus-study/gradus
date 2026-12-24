// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

function source(file: string): string {
  return readFileSync(path.resolve(process.cwd(), file), "utf8");
}

/**
 * AssistantResponse is shared by every chat surface. Learning mode is the
 * chat page, which provides the shared viewer contexts it needs.
 */
test("learning mode provides every shared chat viewer context", () => {
  const layout = source("app/(workspace)/layout.tsx");
  const page = source("features/chat/components/ChatWorkspace.tsx");
  assert.doesNotMatch(page, /ChatRuntimeProvider|WatchingProvider/);
  assert.match(page, /<QuizFollowupProvider>/);
  assert.match(page, /<GeogebraTabProvider>/);
  const response = source("components/common/AssistantResponse.tsx");

  assert.match(layout, /<ChatRuntimeProvider>/);
});

test("learning mode keeps transcript navigation without favorites actions", () => {
  const page = source("features/chat/components/ChatWorkspace.tsx");

  assert.match(page, /<TurnNavigator/);
  assert.match(page, /data-chat-column="true"/);
  assert.doesNotMatch(page, /SaveToNotebookModal|save_favorite/);
});
