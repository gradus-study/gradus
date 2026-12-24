// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

const source = (relative: string) =>
  fs.readFileSync(path.resolve(process.cwd(), relative), "utf8");

test("learning mode is the chat page, inside the workspace runtime", () => {
  // No route of its own any more, so no layout of its own to nest a runtime in.
  assert.doesNotMatch(source("features/chat/components/ChatWorkspace.tsx"), /ChatRuntimeProvider/);
  assert.match(source("features/chat/components/ChatWorkspace.tsx"), /useLearningMode\(/);
});

test("the runtime provider mounts one live state owner", () => {
  const provider = source("features/chat/ChatRuntimeProvider.tsx");
  assert.match(provider, /ChatStateAdapterProvider/);
  assert.doesNotMatch(provider, /createChatStore|ChatActions|ChatStoreProvider/);
  assert.match(provider, /cannot be nested/);
});
