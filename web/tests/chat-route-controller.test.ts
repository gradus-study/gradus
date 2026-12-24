// Modified by the Gradus project, 2026.
import assert from "node:assert/strict";
import test from "node:test";

import {
  shouldRevalidateCachedSession,
} from "../features/chat/controllers/useChatRouteSession";

test("cached revalidation stays deterministic", () => {
  assert.equal(
    shouldRevalidateCachedSession({
      routeSessionId: "session-1",
      selectedSessionId: "session-1",
      hasCachedMessages: true,
      isStreaming: false,
    }),
    true,
  );
  assert.equal(
    shouldRevalidateCachedSession({
      routeSessionId: "session-1",
      selectedSessionId: "session-1",
      hasCachedMessages: true,
      isStreaming: true,
    }),
    false,
  );
});
