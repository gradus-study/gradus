// MIT-licensed project file (not derived from DeepTutor sources).
import assert from "node:assert/strict";
import { test } from "node:test";

import type { Conversations } from "../../core/turn/conversation-reducer";
import { createTurnRoom } from "../../core/turn/turn-room";
import type { TurnProblem } from "../../core/turn/turn-report";

/** One version is on screen and another is being answered. */
function open(endTurn: () => Promise<boolean>) {
  const session = {
    key: "s1", isStreaming: true, activeTurnId: "t1", selectedBranches: { null: 1 },
    messages: [
      { id: 1, role: "user", content: "Why?", parentMessageId: null },
      { id: 2, role: "assistant", content: "So.", parentMessageId: 1 },
      { id: 3, role: "user", content: "Why really?", parentMessageId: null },
      { id: 4, role: "assistant", content: "", parentMessageId: 3 },
    ],
  };
  const problems: TurnProblem[] = [];
  const at = { generation: 0 };
  const room = createTurnRoom({
    conversations: {
      get: () => ({ selectedKey: "s1", sessions: { s1: session } }),
      step: (work: () => unknown) => work(),
      dispatch: () => undefined,
    } as unknown as Conversations,
    connections: { hasUnreportedEnd: () => false },
    queue: { holdDuring: (work) => work() },
    endTurn,
    report: { onProblem: (problem) => void problems.push(problem), onNotice: () => undefined },
    generation: () => at.generation,
  });
  return { at, problems, room, session };
}

test("gives up at once when the request to stop fails", { timeout: 2_000 }, async () => {
  const { problems, room } = open(async () => false);
  assert.equal(await room.make(true), false);
  assert.deepEqual(problems, [{ code: "otherVersionNotStopped", hasWords: true }]);
});

test("does not go on when the version it was for is gone", async () => {
  const { problems, room, session } = open(async () => {
    session.isStreaming = false;
    session.messages.splice(1, 1);
    return true;
  });
  assert.equal(await room.make(false), false);
  assert.deepEqual(problems, [{ code: "otherVersionNotStopped", hasWords: false }]);
});

test("does not hand another account what the last one waits for", async () => {
  const { at, problems, room } = open(() => new Promise(() => {}));
  const first = room.make(true);
  assert.equal(room.make(true), first);
  at.generation += 1;
  room.reset();
  const second = room.make(true);
  assert.notEqual(second, first);
  assert.equal(await first, false);
  // The end of the first leaves the second alone.
  assert.equal(room.make(true), second);
  assert.deepEqual(problems, []);
  at.generation += 1;
  room.reset();
  assert.equal(await second, false);
});
