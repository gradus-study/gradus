// MIT-licensed project file (not derived from DeepTutor sources).
// Shared adapter and module doubles prepare persistent session navigation and page-state scenarios.
import { vi } from "vitest";

import type { ChatState } from "@/features/chat/ChatStateAdapter";
import { initI18n } from "@/i18n/init";
// Compile the page before the first test, whose time limit is for behaviour. Every test
// still evaluates its own copy.
import "@/app/(workspace)/chat/layout";

initI18n("en");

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
    setCreateTarget: vi.fn(),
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


const activeMocks = new Set<string>();

export function mockModule(id: string, factory: Parameters<typeof vi.doMock>[1]) {
  activeMocks.add(id);
  vi.doMock(id, factory);
}

export function mockDynamicPanels() {
  mockModule("next/dynamic", () => ({
    default: () => {
      return function DynamicPanelStub(props: {
        confirmed?: boolean;
        onConfirm?: () => void;
        initialSelected?: unknown;
        currentSessionId?: unknown;
        onApply?: (items: unknown[]) => void;
      }) {
        if (typeof props.onConfirm === "function") {
          return (
            <button
              type="button"
              data-testid="confirm-cap-config"
              data-confirmed={String(Boolean(props.confirmed))}
              onClick={props.onConfirm}
            >
              Confirm
            </button>
          );
        }
        if (typeof props.onApply === "function" && "initialSelected" in props) {
          return (
            <button
              type="button"
              data-testid="apply-question"
              onClick={() => props.onApply?.([{ id: "q-1", question: "What is 2+2?" }])}
            >
              Apply Question
            </button>
          );
        }
        return null;
      };
    },
  }));
}

export function mockCommonDeps(options: {
  useAdapter: () => ReturnType<typeof makeAdapter>;
  getPathname?: () => string;
  getSearchParams?: () => URLSearchParams;
  replace?: ReturnType<typeof vi.fn>;
  useRealRouteSession?: boolean;
  getRouteSessionId?: () => string | null;
  uiLayout?: "classic" | "tm";
  capabilities?: Array<{ value: string; label: string }>;
}) {
  const replace = options.replace ?? vi.fn();
  mockModule("@/features/chat/ChatStateAdapter", () => ({
    useChatStateAdapter: options.useAdapter,
  }));
  if (!options.useRealRouteSession) {
    mockModule("@/features/chat/controllers/useChatRouteSession", () => ({
      useChatRouteSession: () => ({
        sessionId: options.getRouteSessionId?.() ?? null,
        router: { push: vi.fn(), replace },
      }),
    }));
  }
  mockModule("next/navigation", async (importOriginal) => {
    const actual = await importOriginal<typeof import("next/navigation")>();
    return {
      ...actual,
      usePathname: () => options.getPathname?.() ?? "/chat",
      useRouter: () => ({ push: vi.fn(), replace }),
      useSearchParams: () => options.getSearchParams?.() ?? new URLSearchParams(""),
    };
  });
  if (options.uiLayout) {
    mockModule("@/hooks/useUiLayout", () => ({
      useUiLayout: () => options.uiLayout,
    }));
  }
  mockModule("@/context/AppShellContext", () => ({
    useAppShell: () => ({ setActiveSessionId: vi.fn(), language: "en" }),
  }));
  mockModule("@/hooks/useChatWorkspaces", () => ({
    useChatWorkspaces: () => ({ workspaces: [], error: "" }),
  }));
  mockModule("@/hooks/useAuthStatus", () => ({
    useAuthStatus: () => ({ authenticated: true, loading: false, user: null }),
  }));
  const caps = options.capabilities ?? [];
  mockModule("@/features/capabilities/useCapabilityCatalog", () => ({
    useCapabilityCatalog: () => ({
      capabilities: caps,
      visibleCapabilities: caps,
      isLoading: false,
      error: null,
    }),
  }));
}

export function setupSessionSwitch() { window.localStorage.clear(); }

export async function cleanupSessionSwitch() {
  // Vitest applies queued mocks when a module is imported. An import left over from this
  // test would replay the queue beside the next test's own import and, for a moment,
  // remove the mocks that are in use: some modules then get the real dependency.
  await vi.dynamicImportSettled();
  for (const mod of activeMocks) {
    vi.doUnmock(mod);
  }
  activeMocks.clear();
  vi.resetModules();
}
