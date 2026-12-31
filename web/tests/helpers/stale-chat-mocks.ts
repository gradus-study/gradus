// MIT-licensed project file (not derived from DeepTutor sources).
// Network and session replacements shared by stale page tests.

import { vi } from "vitest";

export type Row = {
  id: number;
  role: "user" | "assistant";
  content: string;
  parent: number | null;
  submission?: string;
};

export interface StaleChatFixture {
  connected: boolean;
  sent: Array<Record<string, unknown>>;
  emit: (event: Record<string, unknown>) => void;
  rows: Row[];
  branches: Record<string, number>;
  reads: number;
  savedBranches: Array<Record<string, number>>;
  replacements: Array<Record<string, unknown>>;
  replaced: string[];
  refuseReplacement: string;
}

export const fixture: StaleChatFixture = {
  connected: true,
  sent: [] as Array<Record<string, unknown>>,
  emit: (_event: Record<string, unknown>) => {},
  rows: [] as Row[],
  branches: {} as Record<string, number>,
  reads: 0,
  savedBranches: [] as Array<Record<string, number>>,
  replacements: [] as Array<Record<string, unknown>>,
  replaced: [] as string[],
  refuseReplacement: "",
};

export function createUnifiedTurnClientMock(fixture: StaleChatFixture) {
  return {
    UnifiedTurnClient: class {
      closed = false;
      constructor(emit: (event: Record<string, unknown>) => void) {
        fixture.emit = (event) => {
          if (!this.closed) emit(event);
        };
      }
      get connected() {
        return fixture.connected;
      }
      connect() {}
      disconnect() {
        this.closed = true;
      }
      setResumeState() {}
      async sendAwaitingAck(message: Record<string, unknown>) {
        fixture.sent.push(message);
        return true;
      }
      send(message: Record<string, unknown>) {
        fixture.sent.push(message);
      }
    },
  };
}

export function createSessionApiMock<T extends Record<string, unknown>>(
  actual: T,
  fixture: StaleChatFixture,
) {
  return {
    ...actual,
    supportsSubmissionReplacement: async () => true,
    replaceSubmission: async (original: string, request: Record<string, unknown>) => {
      fixture.replacements.push(request);
      fixture.replaced.push(original);
      if (fixture.refuseReplacement) {
        const detail = { code: "conversation_changed", message: fixture.refuseReplacement };
        vi.stubGlobal("fetch", async () => new Response(JSON.stringify({ detail }), { status: 409 }));
        try {
          return await (actual.replaceSubmission as (...args: unknown[]) => unknown)(
            original,
            request,
          );
        } finally {
          vi.unstubAllGlobals();
        }
      }
      return {
        status: "started",
        session_id: "s1",
        submission_id: request.client_submission_id,
        turn: { id: "t9", status: "running" },
      };
    },
    updateBranchSelection: async (_session: string, branches: Record<string, number>) => {
      fixture.savedBranches.push(branches);
    },
    getSession: async () => {
      fixture.reads += 1;
      return {
        id: "s1",
        session_id: "s1",
        title: "Chat",
        created_at: 1,
        updated_at: Date.now() / 1000,
        status: "completed",
        preferences: {
          selected_branches: { ...fixture.branches },
          llm_selection: { profile_id: "p", model_id: "old" },
          knowledge_bases: ["old-kb"],
          persona: "old-persona",
        },
        messages: fixture.rows.map((row) => ({
          id: row.id,
          session_id: "s1",
          role: row.role,
          content: row.content,
          events: [],
          attachments: [],
          created_at: row.id,
          parent_message_id: row.parent,
          metadata: {
            ...(row.submission ? { client_submission_id: row.submission } : {}),
            ...(row.role === "user"
              ? { request_snapshot: { content: row.content, capability: "chat", language: "en" } }
              : {}),
          },
        })),
      };
    },
  } as T;
}
