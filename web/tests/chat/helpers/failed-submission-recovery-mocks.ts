// Modified by the Gradus project, 2026.
// Recovery boundary doubles share connection, upload and saved-session state.

export const fixture = ({
  connected: false,
  sent: [] as Array<Record<string, unknown>>,
  deleted: [] as number[],
  emit: undefined as undefined | ((event: Record<string, unknown>) => void),
  close: undefined as undefined | (() => void),
  session: undefined as undefined | Record<string, unknown>,
  replacementCalls: [] as Array<{ original: string; request: Record<string, unknown> }>,
  replacementSupported: true,
  replacementFails: false,
  replacementFailureAt: 0,
  replacementPending: null as Promise<void> | null,
});

export function recoveryTurnClientMock() { return ({
  UnifiedTurnClient: class {
    constructor(
      emit: (event: Record<string, unknown>) => void,
      close: () => void,
    ) {
      fixture.emit = emit;
      fixture.close = close;
    }
    get connected() {
      return fixture.connected;
    }
    connect() {}
    disconnect() {}
    send(message: Record<string, unknown>) {
      fixture.sent.push(message);
    }
    sendAwaitingAck(message: Record<string, unknown>) {
      fixture.sent.push(message);
      return Promise.resolve(true);
    }
    setResumeState() {}
  },
}); }

export function recoveryUploadsMock() { return ({
  uploadInlineFiles: async (files: Array<Record<string, unknown>>) =>
    files.map(({ base64: _base64, ...rest }) => ({ ...rest, id: "up-1", upload: true })),
}); }

export function recoverySessionApiMock() { return ({
  supportsSubmissionReplacement: async () => fixture.replacementSupported,
  ConversationChangedError: class extends Error {},
  replaceSubmission: async (original: string, request: Record<string, unknown>) => {
    fixture.replacementCalls.push({ original, request: { ...request } });
    if (fixture.replacementPending) await fixture.replacementPending;
    if (fixture.replacementFails || fixture.replacementFailureAt === fixture.replacementCalls.length) throw new Error("lost recovery receipt");
    return { status: "started", session_id: "s1", submission_id: request.client_submission_id,
      turn: { id: "edited-turn", status: "running" } };
  },
  getSession: async (sessionId: string) => {
    if (!fixture.session) throw new Error("no fixture session configured");
    return {
      ...JSON.parse(JSON.stringify(fixture.session)),
      session_id: sessionId,
      id: sessionId,
    };
  },
  getMessageTrace: async () => ({
    session_id: "",
    message_id: 0,
    events: [],
    total: 0,
  }),
  deleteMessage: async (_sessionId: string, messageId: number) => {
    fixture.deleted.push(messageId);
    return {};
  },
  updateBranchSelection: async () => ({}),
  updateSessionTitle: async () => fixture.session ?? {},
}); }
