// Modified by the Gradus project, 2026.
// Workspace boundary doubles share adapter, route and viewer state across the workspace scenarios.
import type { ChatState } from "@/features/chat/ChatStateAdapter";
import type { SessionSummary } from "@/lib/session-api";
import { vi } from "vitest";

export const fixture = {
  adapter: {
    state: null as unknown as ChatState,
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
    deleteTurn: vi.fn(async () => ({
      detachedThreadIds: [] as string[],
      deletedMessageIds: [] as number[],
    })),
    editMessage: vi.fn(),
    switchBranch: vi.fn(),
    newSession: vi.fn(() => 'draft:general'),
    loadSession: vi.fn(async () => []),
    showCachedSession: vi.fn(() => false),
    loadMessageTrace: vi.fn(async () => undefined),
    releaseMessageTrace: vi.fn(),
    renameSessionTitle: vi.fn(async () => undefined),
    setMasteryPathId: vi.fn(),
  },
  routeSessionId: null as string | null,
  setActiveSessionId: vi.fn(),
  onKnowledgeList: null as (() => Response | Promise<Response>) | null,
  onKnowledgeCheck: null as ((ref: string) => Response | Promise<Response>) | null,
  onToolsFetch: null as (() => Response | Promise<Response>) | null,
  sessionThreads: [] as SessionSummary[],
  coursesEnabled: false,
  viewer: {
    openFileTab: vi.fn(),
    openWebTab: vi.fn(),
    openMarkdownNoteTab: vi.fn(),
    openComposeTab: vi.fn(),
    closeComposeTab: vi.fn(),
    openQuizFollowupTab: vi.fn(),
    openSideChatTab: vi.fn(),
    openSideChatThread: vi.fn(),
    closeSideChatThread: vi.fn(),
    clearSideChatSource: vi.fn(),
    openGeogebraTab: vi.fn(),
    openSubagentTab: vi.fn(),
    focusActivityHome: vi.fn(),
  },
};
type ChatWorkspaceFixture = typeof fixture;

export function chatAdapterMock(fixture: ChatWorkspaceFixture) { return ({
  useChatStateAdapter: () => fixture.adapter,
}); }

export async function chatNavigationMock(importOriginal: <T>() => Promise<T>, fixture: ChatWorkspaceFixture) {
  const actual = await importOriginal<typeof import('next/navigation')>()
  return {
    ...actual,
    useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
    usePathname: () => (fixture.routeSessionId ? `/chat/${fixture.routeSessionId}` : '/chat'),
    useSearchParams: () => new URLSearchParams(''),
  }
}

export async function chatDynamicMock(fixture: ChatWorkspaceFixture) {
  const { forwardRef, useImperativeHandle } = await import('react')
  return {
    default: (loader: () => Promise<unknown>) => {
      if (String(loader).includes('SessionViewerPanel')) {
        return forwardRef(function StubViewer(_props: unknown, ref) {
          useImperativeHandle(ref, () => fixture.viewer as never, [])
          return null
        })
      }
      return () => null
    },
  }
}
