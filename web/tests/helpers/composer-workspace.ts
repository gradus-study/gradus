// MIT-licensed project file (not derived from DeepTutor sources).
// Shared chat workspace state and module mocks for composer scenarios.
import { vi } from "vitest";

import type { ChatState } from "@/features/chat/ChatStateAdapter";

const activeMocks = new Set<string>();

export function makeAdapter(overrides?: Partial<ChatState>) {
  const state = {
    sessionKey: "draft:general",
    sessionId: null,
    sessionTitle: "",
    workspaceId: null,
    workspaceMode: "chat",
    activeCapability: "chat",
    enabledTools: [],
    knowledgeBases: [],
    llmSelection: null,
    personaSelection: "",
    answerBy: null,
    resourceSelection: { skills: [], mcpServers: [] },
    createTarget: null,
    language: "en",
    messages: [],
    selectedBranches: {},
    isStreaming: false,
    status: "idle",
    lastTurnFailed: false,
    submissionFailed: false,
    submissionNotSaved: false,
    submissionNeedsReview: false,
    queuedMessages: [],
    courseProposalUpdates: [],
    masteryPathId: null,
    masterySessionMode: null,
    ...overrides,
  } as unknown as ChatState;

  return {
    state,
    setTools: vi.fn(),
    setCapability: vi.fn(),
    configureSession: vi.fn(),
    setKBs: vi.fn(),
    setLLMSelection: vi.fn(),
    setPersonaSelection: vi.fn(),
    setAnswerBy: vi.fn(),
    setResourceSelection: vi.fn(),
    sendMessage: vi.fn(),
    queueMessage: vi.fn(),
    withdrawQueuedMessage: vi.fn(),
    cancelStreamingTurn: vi.fn(),
    submitUserReply: vi.fn(async () => true),
    regenerateLastMessage: vi.fn(),
    resendLastMessage: vi.fn(),
    deleteTurn: vi.fn(async () => ({ detachedThreadIds: [], deletedMessageIds: [] })),
    editMessage: vi.fn(),
    switchBranch: vi.fn(),
    newSession: vi.fn(() => {
      state.sessionId = null;
      state.sessionKey = "draft:general";
      state.messages = [];
      return "draft:general";
    }),
    loadSession: vi.fn(async (id: string) => {
      state.sessionId = id;
      state.sessionKey = `session:${id}`;
      return [];
    }),
    showCachedSession: vi.fn(() => false),
    loadMessageTrace: vi.fn(async () => undefined),
    releaseMessageTrace: vi.fn(),
    renameSessionTitle: vi.fn(async () => undefined),
    setMasteryPathId: vi.fn(),
  };
}

export function mockModule(id: string, factory: Parameters<typeof vi.doMock>[1]) {
  activeMocks.add(id);
  vi.doMock(id, factory);
}

export function mockWorkspaceShell(options: {
  getAdapter: () => ReturnType<typeof makeAdapter>;
  getRouteSessionId: () => string | null;
}) {
  mockModule("@/features/chat/ChatStateAdapter", () => ({
    useChatStateAdapter: options.getAdapter,
  }));
  mockModule("@/features/chat/controllers/useChatRouteSession", () => ({
    useChatRouteSession: () => ({
      sessionId: options.getRouteSessionId(),
      router: { push: vi.fn(), replace: vi.fn() },
    }),
  }));
  mockModule("next/navigation", async (importOriginal) => {
    const actual = await importOriginal<typeof import("next/navigation")>();
    return {
      ...actual,
      useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
      useSearchParams: () => new URLSearchParams(""),
    };
  });
  mockModule("next/dynamic", () => ({
    default: () => () => null,
  }));
  mockModule("@/context/AppShellContext", () => ({
    useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
  }));
  mockModule("@/hooks/useChatWorkspaces", () => ({
    useChatWorkspaces: () => ({ workspaces: [], error: "" }),
  }));
  mockModule("@/hooks/useAuthStatus", () => ({
    useAuthStatus: () => ({ authenticated: true, loading: false, user: null }),
  }));
  mockModule("@/features/capabilities/useCapabilityCatalog", () => ({
    useCapabilityCatalog: () => ({
      capabilities: [],
      visibleCapabilities: [],
      isLoading: false,
      error: null,
    }),
  }));
}

export function resetComposerWorkspace() {
  window.localStorage.clear();
}

export async function cleanupComposerWorkspace() {
  const { clearOpeningChatSession } = await import("@/lib/chat-opening");
  clearOpeningChatSession();
  // An import left over from this test would disturb the next test's mocks.
  await vi.dynamicImportSettled();
  for (const mod of activeMocks) {
    vi.doUnmock(mod);
  }
  activeMocks.clear();
  vi.resetModules();
}
