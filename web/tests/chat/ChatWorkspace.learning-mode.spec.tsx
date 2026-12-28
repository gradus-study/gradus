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
import { invalidateClientCache } from '@/core/client-cache'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import { invalidateEnabledOptionalToolsCache } from '@/lib/tools-settings'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { signedIn } from '@/tests/helpers/auth-status'
import { installBrowserDatabase } from '@/tests/helpers/browser-database'
import { leaveDraftStore } from '@/tests/helpers/draft-store'
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type RecordedFetch,
} from '@/tests/helpers/boundary'
import { composerText, replaceComposerText, waitForComposerEditor } from '../helpers/composer-editor'

initI18n('en')

const fixture = vi.hoisted(() => ({
  sent: [] as Array<Record<string, unknown>>,
  push: vi.fn(),
  replace: vi.fn(),
  routeSessionId: null as string | null,
  session: null as Record<string, unknown> | null,
  hasCourse: false,
  boundCourse: false,
}))

vi.mock('@/core/turn/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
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
vi.mock('next/navigation', async importOriginal => ({
  ...(await importOriginal<typeof import('next/navigation')>()),
  useRouter: () => ({ push: fixture.push, replace: fixture.replace }),
  usePathname: () => (fixture.routeSessionId ? `/chat/${fixture.routeSessionId}` : '/chat'),
  useSearchParams: () => new URLSearchParams(window.location.search),
}))
vi.mock('next/dynamic', () => ({ default: () => () => null }))

const { default: ChatWorkspace } = await import('@/features/chat/components/ChatWorkspace')

const lastTurn = () => [...fixture.sent].reverse().find(message => message.type === 'start_turn')
const header = () => document.querySelector('.dt-chat-head')
const composerEl = () => document.querySelector('[data-main-composer]')

const calcCourse = {
  course_id: 'c_calc',
  discipline: 'math',
  discipline_sub: '',
  canonical_name: 'Calculus',
  aliases: [],
  path_id: 'p_calc',
  path_status: 'final',
  kind: 'multi_book',
  books: [],
  status: 'active',
  origin: 'user_create',
  revision: 1,
  created_at: 0,
  updated_at: 0,
  outline_prompted_at: null,
}

class StubSocket extends EventTarget {
  static OPEN = 1
  readyState = 1
  send() {}
  close() {}
}

let recorded: RecordedFetch[] = []

function renderPage() {
  return render(
    <AppShellTestProvider>
      <ChatStateAdapterProvider>
        <ChatWorkspace />
      </ChatStateAdapterProvider>
    </AppShellTestProvider>,
  )
}

async function sendText(content = 'Explain limits') {
  const textbox = await waitForComposerEditor()
  await act(async () => {
    replaceComposerText(textbox, content)
  })
  await waitFor(() => expect(composerText(textbox)).toBe(content))
  const send = await screen.findByRole('button', { name: 'Send' })
  await waitFor(() => expect(send).toBeEnabled())
  await act(async () => {
    fireEvent.keyDown(textbox, { key: 'Enter' })
  })
}

async function switchModeTo(target: 'Learning mode' | 'Normal mode') {
  const current = target === 'Learning mode' ? 'Chat mode: Normal mode' : 'Chat mode: Learning mode'
  fireEvent.click(await screen.findByRole('button', { name: current }))
  fireEvent.click(screen.getByRole('menuitemradio', { name: target }))
  await screen.findByRole('button', { name: `Chat mode: ${target}` })
}

beforeEach(() => {
  invalidateClientCache('')
  invalidateEnabledOptionalToolsCache()
  invalidateAuthStatusCache()
  updateRecoveryPrincipal(signedIn())
  installBrowserDatabase()
  localStorage.clear()
  sessionStorage.clear()
  fixture.sent = []
  fixture.push.mockReset()
  fixture.replace.mockReset()
  fixture.routeSessionId = null
  fixture.session = null
  fixture.hasCourse = false
  fixture.boundCourse = false
  recorded = []
  window.history.replaceState(null, '', '/chat')

  vi.stubGlobal('WebSocket', StubSocket)

  const stub = stubFetch((request) => {
    if (request.pathname === '/api/auth/status') {
      return jsonResponse(signedIn())
    }
    if (request.pathname === '/api/capabilities/registered') {
      return jsonResponse({
        capabilities: [
          { id: 'chat', available: true },
          { id: 'tm_mastery', available: true },
          { id: 'mastery_path', available: true },
        ],
      })
    }
    if (request.pathname === '/api/settings/workspace/registrations') {
      return jsonResponse({ workspaces: [] })
    }
    if (request.pathname === '/api/settings/workspace/resources') {
      return jsonResponse({ skills: [], mcp: [], knowledge_bases: [] })
    }
    if (request.pathname === '/api/settings/llm-options') {
      return jsonResponse({
        active: { profile_id: 'demo', model_id: 'deepseek-chat' },
        options: [
          {
            profile_id: 'demo',
            model_id: 'deepseek-chat',
            profile_name: 'Demo',
            model_name: 'DeepSeek Chat',
            model: 'deepseek-chat',
            provider: 'openai',
            is_active_default: true,
          },
        ],
      })
    }
    if (request.pathname === '/api/knowledge-bases/list') {
      return jsonResponse([{ name: 'calculus' }])
    }
    if (request.pathname === '/api/subagents/settings') {
      return jsonResponse({ consult_budget: 3, backends: {} })
    }
    if (request.pathname === '/api/tools') {
      return jsonResponse({
        enabled_optional_tools: ['reason'],
        tools: [{ name: 'web_search', toggleable: true, available: true }],
      })
    }
    if (request.pathname === '/api/sessions/capabilities') {
      return jsonResponse({ submission_replacement: false })
    }
    if (request.pathname === '/api/courses') {
      return jsonResponse({ courses: fixture.hasCourse ? [calcCourse] : [] })
    }
    const unbindMatch = /^\/api\/courses\/sessions\/([^/]+)\/unbind$/.exec(request.pathname)
    if (unbindMatch && request.method === 'POST') {
      fixture.boundCourse = false
      return jsonResponse({ unbound: true, previous_course_id: 'c_calc', binding: null })
    }
    const courseSessionMatch = /^\/api\/courses\/sessions\/([^/]+)$/.exec(request.pathname)
    if (courseSessionMatch && request.method === 'GET') {
      const sessionId = decodeURIComponent(courseSessionMatch[1])
      return jsonResponse(
        fixture.boundCourse
          ? {
              binding: {
                binding_id: 'b1',
                session_id: sessionId,
                course_id: 'c_calc',
                state: 'bound',
                source: 'jev_auto',
                confirmed: true,
                origin_turn_id: 't1',
                created_at: 0,
                resolved_at: 0,
                ended_at: null,
              },
              course: calcCourse,
              proposals: [],
            }
          : { binding: null, course: null, proposals: [] },
      )
    }
    const topicEventsMatch = /^\/api\/mastery-paths\/topics\/([^/]+)\/events$/.exec(request.pathname)
    if (topicEventsMatch) {
      return jsonResponse({ events: [] })
    }
    const topicMatch = /^\/api\/mastery-paths\/topics\/([^/]+)$/.exec(request.pathname)
    if (topicMatch && request.method === 'GET') {
      const pathId = decodeURIComponent(topicMatch[1])
      return jsonResponse({
        path_id: pathId,
        path_revision: 1,
        name: 'Calculus',
        sources: [],
        next: { knowledge_point_id: 'kp1', knowledge_point_name: 'Limits' },
        map: { complete: false, modules: [], counts: { mastered: 0, learning: 0, new: 0, total: 0 } },
      })
    }
    if (request.pathname.endsWith('/mode') && request.method === 'PUT') {
      return jsonResponse({ session_id: 's1', mode: 'study' })
    }
    const sessionOrgMatch = /^\/api\/sessions\/([^/]+)\/organization$/.exec(request.pathname)
    if (sessionOrgMatch) {
      const sessionId = decodeURIComponent(sessionOrgMatch[1])
      return jsonResponse({ session: { session_id: sessionId, title: '', preferences: {} } })
    }
    const threadsMatch = /^\/api\/sessions\/([^/]+)\/threads$/.exec(request.pathname)
    if (threadsMatch) {
      return jsonResponse({ threads: [] })
    }
    if (request.pathname.endsWith('/events')) {
      return jsonResponse({ session_id: '', message_id: 0, events: [], total: 0 })
    }
    if (request.pathname.endsWith('/branch-selection')) {
      return jsonResponse({ selected_branches: {} })
    }
    const sessionMatch = /^\/api\/sessions\/([^/]+)$/.exec(request.pathname)
    if (sessionMatch && request.method === 'GET' && fixture.session) {
      const sessionId = decodeURIComponent(sessionMatch[1])
      return jsonResponse({
        ...JSON.parse(JSON.stringify(fixture.session)),
        id: sessionId,
        session_id: sessionId,
      })
    }
    return undefined
  })
  recorded = stub.calls
})

afterEach(async () => {
  await leaveDraftStore()
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

it('a new conversation switches mode in place: no navigation, the same header and composer', async () => {
  renderPage()
  await screen.findByRole('button', { name: 'Chat mode: Normal mode' })
  // Wait for knowledge bases to load, then check them in the + menu.
  await waitFor(() =>
    expect(recorded.some((c) => c.pathname === '/api/knowledge-bases/list')).toBe(true),
  )
  fireEvent.click(screen.getByRole('button', { name: 'Add' }))
  fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
  expect(screen.getByRole('menuitemcheckbox', { name: 'calculus' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Add' }))

  const headerBefore = header()
  const composerBefore = composerEl()
  expect(headerBefore).not.toBeNull()
  expect(composerBefore).not.toBeNull()

  await switchModeTo('Learning mode')
  expect(header()).toBe(headerBefore)
  expect(composerEl()).toBe(composerBefore)
  // Learning mode: no knowledge base entry, no web search switch, persona chip says why it waits.
  fireEvent.click(screen.getByRole('button', { name: 'Add' }))
  expect(screen.queryByRole('menuitem', { name: /Knowledge bases/ })).toBeNull()
  expect(screen.queryByRole('menuitemcheckbox', { name: 'Web search' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Add' }))
  const personaChip = screen.getByRole('button', { name: 'Persona: Default' })
  expect(personaChip).toHaveAttribute('aria-disabled', 'true')
  fireEvent.click(personaChip)
  expect(screen.getByRole('dialog', { name: 'Persona' })).toHaveTextContent(
    "Learning mode uses the tutor's own voice for now.",
  )
  fireEvent.keyDown(personaChip, { key: 'Escape' })

  await switchModeTo('Normal mode')
  fireEvent.click(screen.getByRole('button', { name: 'Add' }))
  fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
  expect(screen.getByRole('menuitemcheckbox', { name: 'calculus' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Add' }))
  expect(header()).toBe(headerBefore)
  expect(composerEl()).toBe(composerBefore)

  expect(fixture.push).not.toHaveBeenCalled()
  expect(fixture.replace).not.toHaveBeenCalled()
  expect(window.location.pathname + window.location.search).toBe('/chat')
})

it('learning mode turns run the tutor loop with no model of their own; normal mode turns do not', async () => {
  renderPage()
  await switchModeTo('Learning mode')
  await sendText()
  await waitFor(() => expect(lastTurn()).toBeDefined())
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
  await screen.findByRole('button', { name: 'Chat mode: Normal mode' })
  await waitFor(() =>
    expect(recorded.some((c) => c.pathname === '/api/settings/llm-options')).toBe(true),
  )
  await act(async () => {})
  await sendText()
  await waitFor(() => expect(lastTurn()).toBeDefined())
  const turn = lastTurn()
  expect(turn?.llm_selection).toEqual({ profile_id: 'demo', model_id: 'deepseek-chat' })
  expect(turn?.workspace_mode ?? null).not.toBe('mastery_path')
  expect(turn?.capability ?? '').not.toBe('tm_mastery')
})

it('/chat?mode=learning&path=…&kind=outline opens a new conversation in learning mode on that path', async () => {
  window.history.replaceState(null, '', '/chat?mode=learning&path=p_calc&kind=outline')
  renderPage()
  await screen.findByRole('button', { name: 'Chat mode: Learning mode' })
  // The outline type opens with its own first message (the hand-off's request).
  await waitFor(() => expect(lastTurn()).toBeDefined())
  expect(lastTurn()).toMatchObject({
    capability: 'mastery_path',
    workspace_mode: 'mastery_path',
    mastery_path_id: 'p_calc',
    mastery_session_mode: 'outline',
    llm_selection: null,
  })
  await waitFor(() =>
    expect(
      recorded.some((c) => c.pathname === '/api/mastery-paths/topics/p_calc' && c.method === 'GET'),
    ).toBe(true),
  )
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
  const modeLabel = await screen.findByText('Learning mode')
  const chip = modeLabel.closest('.tm-composer-mode')
  expect(chip?.tagName).toBe('SPAN')
  expect(chip).toHaveAttribute('aria-disabled', 'true')
  expect(screen.queryByRole('button', { name: /^Chat mode:/ })).toBeNull()
})

it('out of its course, a learning conversation stays on the page and its next turn carries no path', async () => {
  fixture.routeSessionId = 's1'
  fixture.hasCourse = true
  fixture.boundCourse = true
  fixture.session = {
    id: 's1', session_id: 's1', title: 'Limits', created_at: 1, updated_at: 1, status: 'completed',
    messages: [
      { id: 1, role: 'user', content: 'Explain limits', created_at: 1 },
      { id: 2, role: 'assistant', content: 'A limit is…', created_at: 2 },
    ],
    preferences: { workspace_mode: 'mastery_path', mastery_session_mode: 'study', capability: 'tm_mastery', knowledge_bases: ['calculus'] },
  }
  renderPage()
  await screen.findByText('Learning mode')
  // Wait for the conversation to adopt its bound course's path before unbinding.
  await waitFor(() =>
    expect(
      recorded.some((c) => c.pathname === '/api/mastery-paths/topics/p_calc' && c.method === 'GET'),
    ).toBe(true),
  )
  const courseChip = await screen.findByRole('button', { name: 'Course: Calculus' })
  await waitFor(() => expect(courseChip).toBeEnabled())
  fireEvent.click(courseChip)
  await act(async () => {
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
  })
  await screen.findByRole('button', { name: 'Choose course' })
  await sendText()
  await waitFor(() => expect(lastTurn()).toBeDefined())
  expect(lastTurn()?.mastery_path_id ?? null).toBeNull()
  expect(lastTurn()?.workspace_mode).toBe('mastery_path')
  expect(lastTurn()?.knowledge_bases).toEqual([])
  expect(fixture.push).not.toHaveBeenCalled()
  expect(fixture.replace).not.toHaveBeenCalled()
})
