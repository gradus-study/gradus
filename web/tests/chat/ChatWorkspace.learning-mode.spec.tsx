// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * Learning mode is a mode of the one chat page. These mount the real
 * ChatWorkspace on the real chat state (the turn transport stubbed) and check
 * what the user decided:
 *
 * - switching a new conversation's mode happens in place: no navigation, and
 *   the header and composer are the same elements before and after;
 * - learning mode's turns run the tutor loop with no model of their own, and
 *   normal mode's do not;
 * - `/chat?mode=learning&path=…&kind=…` opens a new conversation in learning
 *   mode on that course path;
 * - a started conversation keeps its mode;
 * - out of its course, a learning conversation stays where it is.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ChatStateAdapterProvider } from '@/features/chat/ChatStateAdapter'
import { initI18n } from '@/i18n/init'
import { updateRecoveryPrincipal } from '@/lib/recovery-principal'

initI18n('en')

const fixture = vi.hoisted(() => ({
  sent: [] as Array<Record<string, unknown>>,
  emit: undefined as undefined | ((event: Record<string, unknown>) => void),
  push: vi.fn(),
  replace: vi.fn(),
  routeSessionId: null as string | null,
  session: null as Record<string, unknown> | null,
  composerProps: null as Record<string, unknown> | null,
  chipProps: null as Record<string, unknown> | null,
  composerMounts: 0,
  topic: vi.fn(),
}))

vi.mock('@/features/chat/transport/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
    constructor(emit: (event: Record<string, unknown>) => void) {
      fixture.emit = emit
    }
    get connected() {
      return true
    }
    connect() {}
    disconnect() {}
    send(message: Record<string, unknown>) {
      fixture.sent.push(message)
    }
    sendAwaitingAck(message: Record<string, unknown>) {
      fixture.sent.push(message)
      return Promise.resolve(true)
    }
    setResumeState() {}
  },
}))

vi.mock('@/features/chat/controllers/useChatRouteSession', () => ({
  useChatRouteSession: () => ({
    sessionId: fixture.routeSessionId,
    router: { push: fixture.push, replace: fixture.replace },
  }),
}))
vi.mock('next/navigation', async importOriginal => ({
  ...(await importOriginal<typeof import('next/navigation')>()),
  useRouter: () => ({ push: fixture.push, replace: fixture.replace }),
  usePathname: () => '/chat',
  useSearchParams: () => new URLSearchParams(window.location.search),
}))
vi.mock('next/dynamic', () => ({ default: () => () => null }))
vi.mock('@/components/chat/home/LazySessionViewerPanel', async () => {
  const { forwardRef } = await import('react')
  return { default: forwardRef(function StubViewer() { return null }) }
})
vi.mock('@/hooks/useUiLayout', () => ({ useUiLayout: () => 'tm' }))
vi.mock('@/features/capabilities/useCapabilityCatalog', () => ({
  useCapabilityCatalog: () => ({
    capabilities: [
      { value: '', label: 'Chat', description: '', allowedTools: ['web_search', 'reason'], defaultTools: [] },
      { value: 'tm_mastery', label: 'Course Study', description: '', allowedTools: ['web_search', 'reason'], defaultTools: [] },
    ],
    visibleCapabilities: [{ value: '', label: 'Chat', description: '', allowedTools: [] }],
    isLoading: false,
  }),
}))
vi.mock('@/context/AppShellContext', () => ({
  useAppShell: () => ({ setActiveSessionId: vi.fn(), language: 'en' }),
}))
vi.mock('@/hooks/useChatWorkspaces', () => ({ useChatWorkspaces: () => ({ workspaces: [], error: '' }) }))
vi.mock('@/hooks/useWorkspaceBinding', () => ({
  useWorkspaceBinding: () => ({ selectWorkspace: vi.fn(), error: '', pending: false }),
}))
vi.mock('@/hooks/useComposerResources', () => ({ useComposerResources: () => ({ skills: [], mcp: [] }) }))
vi.mock('@/hooks/useLLMOptions', () => ({
  useLLMOptions: () => ({
    options: [],
    activeDefault: { profile_id: 'demo', model_id: 'deepseek-chat' },
    loading: false,
    error: '',
    refresh: vi.fn(),
  }),
}))
vi.mock('@/hooks/useContextBudget', () => ({ useContextBudget: () => null }))
vi.mock('@/hooks/useMasteryPathActivity', () => ({
  useMasteryPathActivity: () => ({ revision: 0, signal: 0, refresh: vi.fn() }),
}))
vi.mock('@/hooks/useSessionOrganization', () => ({ useSessionOrganization: () => ({ row: null, apply: () => {} }) }))
vi.mock('@/lib/task-board-store', () => ({ useTaskBoard: () => ({ board: null }) }))
vi.mock('@/lib/session-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/session-api')>()),
  supportsSubmissionReplacement: async () => false,
  getSession: async (sessionId: string) => ({ ...JSON.parse(JSON.stringify(fixture.session)), id: sessionId, session_id: sessionId }),
  getMessageTrace: async () => ({ session_id: '', message_id: 0, events: [], total: 0 }),
  updateBranchSelection: async () => ({}),
  updateSessionOrganization: async () => ({}),
  getSessionOrganization: async (sessionId: string) => ({ session_id: sessionId, title: '', preferences: {} }),
  deleteSession: async () => undefined,
  listSessionThreads: async () => [],
}))
vi.mock('@/lib/learning-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/learning-api')>()),
  fetchMasteryTopic: fixture.topic,
  setMasterySessionMode: async () => ({}),
}))
vi.mock('@/lib/course-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/course-api')>()),
  getCourseSession: async () => ({ binding: null, course: null, proposals: [] }),
}))
vi.mock('@/features/knowledge/api/catalog', () => ({
  listKnowledgeBases: async () => [{ name: 'calculus' }],
}))
vi.mock('@/lib/subagents-api', () => ({ getSubagentSettings: async () => ({ consult_budget: 3 }) }))
vi.mock('@/lib/tools-settings', () => ({
  getEnabledOptionalTools: async () => ['reason'],
  invalidateEnabledOptionalToolsCache: vi.fn(),
}))
vi.mock('@/lib/notifications', () => ({ notify: vi.fn() }))
vi.mock('@/lib/web-search-tool', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/web-search-tool')>()),
  fetchWebSearchTool: async () => ({ available: true, enabled: true }),
}))
vi.mock('@/features/ui-layout/tm/course/CourseChip', () => ({
  CourseChip: (props: Record<string, unknown>) => {
    fixture.chipProps = props
    return <span data-testid="chip" />
  },
}))
vi.mock('@/components/chat/home/ChatComposer', async () => {
  const { useEffect } = await import('react')
  return {
    default: function StubComposer(props: Record<string, unknown> & { onSend?: (content: string) => void }) {
      fixture.composerProps = props
      useEffect(() => {
        fixture.composerMounts += 1
      }, [])
      return (
        <div data-testid="composer">
          <button type="button" onClick={() => props.onSend?.('Explain limits')}>
            Send
          </button>
        </div>
      )
    },
  }
})
vi.mock('@/features/chat/messages', () => ({ ChatMessageList: () => <div data-testid="message-list" /> }))
vi.mock('@/components/chat/home/TurnNavigator', () => ({ TurnNavigator: () => null }))
vi.mock('@/components/chat/preview/FilePreviewDrawer', () => ({ default: () => null }))

const { default: ChatWorkspace } = await import('@/features/chat/components/ChatWorkspace')

type Gradus = { mode: string; onModeChange?: (mode: string) => void; webSearch: unknown; persona: { disabledReason?: string } }
const gradus = () => fixture.composerProps?.gradus as Gradus
const lastTurn = () => [...fixture.sent].reverse().find(message => message.type === 'start_turn')
const header = () => document.querySelector('.dt-chat-head')

function renderPage() {
  return render(
    <ChatStateAdapterProvider>
      <ChatWorkspace />
    </ChatStateAdapterProvider>,
  )
}

beforeEach(() => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  localStorage.clear()
  sessionStorage.clear()
  fixture.sent = []
  fixture.push.mockReset()
  fixture.replace.mockReset()
  fixture.routeSessionId = null
  fixture.composerProps = null
  fixture.chipProps = null
  fixture.composerMounts = 0
  fixture.topic.mockReset()
  fixture.topic.mockImplementation(async (pathId: string) => ({
    path_id: pathId,
    path_revision: 1,
    name: 'Calculus',
    sources: [],
    next: { knowledge_point_id: 'kp1', knowledge_point_name: 'Limits' },
    map: { complete: false, modules: [], counts: { mastered: 0, learning: 0, new: 0, total: 0 } },
  }))
  fixture.session = null
  window.history.replaceState(null, '', '/chat')
})

afterEach(() => {
  window.history.replaceState(null, '', '/')
})

it('a new conversation switches mode in place: no navigation, the same header and composer', async () => {
  renderPage()
  await waitFor(() => expect(gradus()?.mode).toBe('normal'))
  await waitFor(() => expect(fixture.composerProps?.knowledgeBases).toEqual([{ name: 'calculus' }]))
  expect(fixture.composerProps?.onToggleKB).toBeTypeOf('function')
  const headerBefore = header()
  const composerBefore = screen.getByTestId('composer')
  expect(headerBefore).not.toBeNull()
  expect(gradus().onModeChange).toBeTypeOf('function')
  const mounts = fixture.composerMounts

  await act(async () => gradus().onModeChange?.('learning'))
  await waitFor(() => expect(gradus().mode).toBe('learning'))
  expect(fixture.composerProps?.knowledgeBases).toEqual([])
  expect(fixture.composerProps?.selectedKnowledgeBases).toEqual([])
  expect(header()).toBe(headerBefore)
  expect(screen.getByTestId('composer')).toBe(composerBefore)
  expect(fixture.composerMounts).toBe(mounts)
  // Learning mode: no web search switch, the persona chip says why it waits.
  expect(gradus().webSearch).toBeNull()
  expect(gradus().persona.disabledReason).toBeTruthy()

  await act(async () => gradus().onModeChange?.('normal'))
  await waitFor(() => expect(gradus().mode).toBe('normal'))
  expect(fixture.composerProps?.knowledgeBases).toEqual([{ name: 'calculus' }])
  expect(fixture.composerProps?.onToggleKB).toBeTypeOf('function')
  expect(header()).toBe(headerBefore)
  expect(screen.getByTestId('composer')).toBe(composerBefore)
  expect(fixture.composerMounts).toBe(mounts)

  expect(fixture.push).not.toHaveBeenCalled()
  expect(fixture.replace).not.toHaveBeenCalled()
  expect(window.location.pathname + window.location.search).toBe('/chat')
})

it('learning mode turns run the tutor loop with no model of their own; normal mode turns do not', async () => {
  renderPage()
  await waitFor(() => expect(gradus()?.mode).toBe('normal'))
  await act(async () => gradus().onModeChange?.('learning'))
  await waitFor(() => expect(gradus().mode).toBe('learning'))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()).toMatchObject({
    capability: 'tm_mastery',
    workspace_mode: 'mastery_path',
    mastery_session_mode: 'study',
    llm_selection: null,
  })
  // Unfiled: no course path until the backend files it.
  expect(lastTurn()?.mastery_path_id ?? null).toBeNull()
})

it('normal mode sends the chosen model and no learning state', async () => {
  renderPage()
  await waitFor(() => expect(gradus()?.mode).toBe('normal'))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  const turn = lastTurn()
  expect(turn?.llm_selection).toEqual({ profile_id: 'demo', model_id: 'deepseek-chat' })
  expect(turn?.workspace_mode ?? null).not.toBe('mastery_path')
  expect(turn?.capability ?? '').not.toBe('tm_mastery')
})

it('/chat?mode=learning&path=…&kind=outline opens a new conversation in learning mode on that path', async () => {
  window.history.replaceState(null, '', '/chat?mode=learning&path=p_calc&kind=outline')
  renderPage()
  await waitFor(() => expect(gradus()?.mode).toBe('learning'))
  await waitFor(() => expect(fixture.topic).toHaveBeenCalledWith('p_calc', expect.anything()))
  // The outline type opens with its own first message (the hand-off's request).
  await waitFor(() => expect(lastTurn()).toBeDefined())
  expect(lastTurn()).toMatchObject({
    capability: 'mastery_path',
    workspace_mode: 'mastery_path',
    mastery_path_id: 'p_calc',
    mastery_session_mode: 'outline',
    llm_selection: null,
  })
  expect(fixture.push).not.toHaveBeenCalled()
})

it('a started conversation keeps its mode: no switch is offered', async () => {
  fixture.routeSessionId = 's1'
  fixture.session = {
    id: 's1', session_id: 's1', title: 'Limits', created_at: 1, updated_at: 1, status: 'completed',
    messages: [
      { id: 1, role: 'user', content: 'Explain limits', created_at: 1 },
      { id: 2, role: 'assistant', content: 'A limit is…', created_at: 2 },
    ],
    preferences: { workspace_mode: 'mastery_path', mastery_path_id: 'p_calc', mastery_session_mode: 'study', capability: 'tm_mastery' },
  }
  renderPage()
  await waitFor(() => expect(gradus()?.mode).toBe('learning'))
  expect(gradus().onModeChange).toBeUndefined()
})

it('out of its course, a learning conversation stays on the page and its next turn carries no path', async () => {
  fixture.routeSessionId = 's1'
  fixture.session = {
    id: 's1', session_id: 's1', title: 'Limits', created_at: 1, updated_at: 1, status: 'completed',
    messages: [
      { id: 1, role: 'user', content: 'Explain limits', created_at: 1 },
      { id: 2, role: 'assistant', content: 'A limit is…', created_at: 2 },
    ],
    preferences: { workspace_mode: 'mastery_path', mastery_path_id: 'p_calc', mastery_session_mode: 'study', capability: 'tm_mastery', knowledge_bases: ['calculus'] },
  }
  renderPage()
  await waitFor(() => expect(gradus()?.mode).toBe('learning'))
  await waitFor(() => expect(fixture.chipProps?.sessionId).toBe('s1'))
  const onRemoved = fixture.chipProps?.onRemoved as (sessionId: string) => void
  await act(async () => onRemoved('s1'))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.mastery_path_id ?? null).toBeNull()
  expect(lastTurn()?.workspace_mode).toBe('mastery_path')
  expect(lastTurn()?.knowledge_bases).toEqual([])
  expect(fixture.push).not.toHaveBeenCalled()
  expect(fixture.replace).not.toHaveBeenCalled()
})
