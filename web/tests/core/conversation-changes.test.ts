// MIT-licensed project file (not derived from DeepTutor sources).
// Changes a learner makes to the open conversation.
import assert from "node:assert/strict";
import test from "node:test";

import { createConversationReducer } from "../../core/turn/conversation-reducer";
import {
  createSessionEntry,
  initialState,
  type ProviderState,
} from "../../core/turn/conversation-state";
import { createConversationChanges } from "../../core/turn/conversation-changes";
import type { ConversationReader } from "../../core/turn/conversation-reader";
import type { TurnReport } from "../../core/turn/turn-report";

function harness() {
  let state: ProviderState = {
    ...initialState,
    selectedKey: "session-a",
    sessions: {
      "session-a": {
        ...createSessionEntry("session-a", "en", "session-a"),
        sessionTitle: "Before",
      },
    },
  };
  const reducer = createConversationReducer({ responseLanguage: () => "en" });
  const conversations = {
    get: () => state,
    dispatch: (action: Parameters<typeof reducer>[1]) => {
      state = reducer(state, action);
    },
    step: <T>(work: () => T) => work(),
  };
  const report: TurnReport = {
    onProblem: problem => assert.fail(String(problem)),
    onNotice: notice => assert.fail(String(notice)),
  };
  const reader = {
    read: async () => [],
  } as unknown as ConversationReader;
  const changes = createConversationChanges({
    conversations,
    reader,
    server: {
      updateBranchSelection: async () => undefined,
      updateSessionTitle: async (_id, title) => ({ title: title.toUpperCase() }),
      deleteMessage: async () => ({ detachedThreadIds: [], deletedMessageIds: [] }),
    },
    report,
    newDraftKey: () => "draft-a",
    generation: () => 1,
  });
  return { changes, conversations };
}

test("renaming trims the title and displays the server-confirmed name", async () => {
  const { changes, conversations } = harness();

  await changes.rename("  After  ");

  assert.equal(conversations.get().sessions["session-a"].sessionTitle, "AFTER");
});

test("a blank rename leaves the conversation title alone", async () => {
  const { changes, conversations } = harness();

  await changes.rename("   ");

  assert.equal(conversations.get().sessions["session-a"].sessionTitle, "Before");
});

test("starting a conversation selects its new draft", () => {
  const { changes, conversations } = harness();

  const key = changes.startConversation({ capability: "deep_research" });

  assert.equal(key, "draft-a");
  assert.equal(conversations.get().selectedKey, key);
  assert.equal(conversations.get().sessions[key].activeCapability, "deep_research");
});
