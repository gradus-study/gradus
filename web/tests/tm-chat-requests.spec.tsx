// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * What the Gradus chat page's controls make a turn send,
 * through the real chat state and turn builder: the web search switch, the
 * learning mode's model, and the course path after "remove from course".
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'
import { initI18n } from '@/i18n/init'
import { invalidateClientCache } from '@/core/client-cache'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')

const fixture = vi.hoisted(() => ({
  sent: [] as Array<Record<string, unknown>>,
  session: null as Record<string, unknown> | null,
  replace: vi.fn(),
  push: vi.fn(),
  unbind: vi.fn(),
  emit: undefined as undefined | ((event: Record<string, unknown>) => void),
}))

vi.mock('@/core/turn/UnifiedTurnClient', () => ({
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
vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: fixture.push, replace: fixture.replace }),
}))

const { useTeachingModelTurn, useTurnTools, useWebSearchChoice } = await import('@/features/ui-layout/tm/composer/useGradusTurn')
const { CourseChip } = await import('@/features/ui-layout/tm/course/CourseChip')
const { useLeaveCourse } = await import('@/features/ui-layout/tm/course/course-choices')

const mathCourse = {
  course_id: 'c1',
  discipline: 'math',
  discipline_sub: '',
  canonical_name: '高等数学',
  aliases: [],
  path_id: 'p_c1',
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

const lastTurn = () => [...fixture.sent].reverse().find(message => message.type === 'start_turn')

function Send() {
  const { sendMessage } = useChatStateAdapter()
  return <button onClick={() => sendMessage('Explain limits')}>Send</button>
}

function Load() {
  const { loadSession } = useChatStateAdapter()
  return <button onClick={() => void loadSession('s1')}>Load</button>
}

beforeEach(() => {
  window.history.replaceState(null, '', '/chat')
  invalidateClientCache('')
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  localStorage.clear()
  sessionStorage.clear()
  fixture.sent = []
  fixture.replace.mockReset()
  fixture.push.mockReset()
  fixture.unbind.mockReset()
  fixture.session = {
    id: 's1', session_id: 's1', title: 'Limits', created_at: 1, updated_at: 1, status: 'completed', messages: [],
    preferences: { mastery_path_id: 'p_c1', workspace_mode: 'mastery_path', capability: 'tm_mastery' },
  }

  stubFetch((request) => {
    if (request.pathname === '/api/sessions/capabilities') {
      return jsonResponse({ submission_replacement: false })
    }
    if (request.pathname === '/api/settings/workspace/registrations') {
      return jsonResponse({ workspaces: [] })
    }
    if (request.pathname === '/api/courses') {
      return jsonResponse({ courses: [mathCourse] })
    }
    const unbindMatch = /^\/api\/courses\/sessions\/([^/]+)\/unbind$/.exec(request.pathname)
    if (unbindMatch && request.method === 'POST') {
      const sessionId = decodeURIComponent(unbindMatch[1])
      fixture.unbind(sessionId)
      return jsonResponse({ unbound: true, previous_course_id: 'c1', binding: null })
    }
    const courseSessionMatch = /^\/api\/courses\/sessions\/([^/]+)$/.exec(request.pathname)
    if (courseSessionMatch && request.method === 'GET') {
      const sessionId = decodeURIComponent(courseSessionMatch[1])
      return jsonResponse({
        binding: {
          binding_id: 'b1',
          session_id: sessionId,
          course_id: 'c1',
          state: 'bound',
          source: 'jev_auto',
          confirmed: true,
          origin_turn_id: 't1',
          created_at: 0,
          resolved_at: 0,
          ended_at: null,
        },
        course: mathCourse,
        proposals: [],
      })
    }
    const sessionMatch = /^\/api\/sessions\/([^/]+)$/.exec(request.pathname)
    if (sessionMatch && request.method === 'GET') {
      const sessionId = decodeURIComponent(sessionMatch[1])
      return jsonResponse({
        ...JSON.parse(JSON.stringify(fixture.session)),
        id: sessionId,
        session_id: sessionId,
      })
    }
    if (request.pathname.endsWith('/events')) {
      return jsonResponse({ session_id: '', message_id: 0, events: [], total: 0 })
    }
    if (request.pathname.endsWith('/branch-selection')) {
      return jsonResponse({ selected_branches: {} })
    }
    return undefined
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function WebSwitchHarness() {
  const [on, setOn] = useState<boolean | null>(null)
  useTurnTools({ settingsTools: ['reason'], allowedTools: ['reason', 'web_search'], webSearchOn: on })
  return (
    <>
      <button onClick={() => setOn(true)}>Web on</button>
      <button onClick={() => setOn(false)}>Web off</button>
      <Send />
    </>
  )
}

it('the web search switch changes the tools the next turn sends', async () => {
  render(<ChatStateAdapterProvider><WebSwitchHarness /></ChatStateAdapterProvider>)
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason'])
  await act(async () => fireEvent.click(screen.getByText('Web on')))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason', 'web_search'])
  await act(async () => fireEvent.click(screen.getByText('Web off')))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason'])
})

function DefaultWebHarness({ available = true }: { available?: boolean }) {
  const web = useWebSearchChoice({ available, loading: false })
  useTurnTools({ settingsTools: ['reason'], allowedTools: ['reason', 'web_search'], webSearchOn: web.on })
  return (
    <>
      <span data-testid="web">{String(web.on)}</span>
      <button onClick={() => web.setOn(false)}>Web off</button>
      <Send />
    </>
  )
}

it('web search is on by default: a new chat sends it, though Settings left it off', async () => {
  render(<ChatStateAdapterProvider><DefaultWebHarness /></ChatStateAdapterProvider>)
  expect(screen.getByTestId('web').textContent).toBe('true')
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason', 'web_search'])
})

it('turned off, web search stays off for that conversation, after its draft gets a server id too', async () => {
  render(<ChatStateAdapterProvider><DefaultWebHarness /></ChatStateAdapterProvider>)
  await act(async () => fireEvent.click(screen.getByText('Web off')))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason'])
  // The server names the conversation; the next turn keeps the choice.
  const sessionEvent = { type: 'session', source: 'chat', stage: '', content: '', turn_id: 't1', seq: 0, timestamp: 1, metadata: { session_id: 'server-1', turn_id: 't1' } }
  await act(async () => fixture.emit?.(sessionEvent))
  await act(async () => fixture.emit?.({ type: 'done', source: 'chat', stage: 'responding', content: '', turn_id: 't1', seq: 1, timestamp: 1, metadata: { status: 'completed' } }))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason'])
})

it('where web search is unavailable nothing is switched: Settings decides', async () => {
  render(<ChatStateAdapterProvider><DefaultWebHarness available={false} /></ChatStateAdapterProvider>)
  expect(screen.getByTestId('web').textContent).toBe('null')
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.tools).toEqual(['reason'])
})

function ModelHarness({ learning }: { learning: boolean }) {
  const { setLLMSelection } = useChatStateAdapter()
  useTeachingModelTurn(learning)
  return (
    <>
      <button onClick={() => setLLMSelection({ profile_id: 'demo', model_id: 'deepseek-chat' })}>Pick model</button>
      <Send />
    </>
  )
}

it('learning mode sends no model of its own; normal mode sends the chosen one', async () => {
  const { unmount } = render(<ChatStateAdapterProvider><ModelHarness learning={false} /></ChatStateAdapterProvider>)
  await act(async () => fireEvent.click(screen.getByText('Pick model')))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.llm_selection).toEqual({ profile_id: 'demo', model_id: 'deepseek-chat' })
  unmount()
  fixture.sent = []
  render(<ChatStateAdapterProvider><ModelHarness learning /></ChatStateAdapterProvider>)
  await act(async () => fireEvent.click(screen.getByText('Pick model')))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()).toBeDefined()
  expect(lastTurn()?.llm_selection).toBeNull()
})

function ChatPageChip() {
  const leaveCourse = useLeaveCourse()
  return <CourseChip sessionId="s1" onRemoved={leaveCourse} />
}

async function loadBoundConversation() {
  await act(async () => fireEvent.click(screen.getByText('Load')))
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.mastery_path_id).toBe('p_c1')
}

async function removeFromCourse() {
  fireEvent.click(await screen.findByRole('button', { name: /高等数学/ }))
  await act(async () => fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' })))
  expect(fixture.unbind).toHaveBeenCalledWith('s1')
}

it('/chat: after "remove from course" the next turn carries no course path', async () => {
  render(<ChatStateAdapterProvider><Load /><Send /><ChatPageChip /></ChatStateAdapterProvider>)
  await loadBoundConversation()
  await removeFromCourse()
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.mastery_path_id ?? null).toBeNull()
  expect(fixture.replace).not.toHaveBeenCalled()
})

function ModeProbe() {
  const { state } = useChatStateAdapter()
  return <span data-testid="mode">{`${state.workspaceMode ?? 'normal'}:${state.masteryPathId ?? 'none'}`}</span>
}

it('learning mode: after "remove from course" the conversation stays, unfiled, and its next turn carries no course path', async () => {
  render(<ChatStateAdapterProvider><Load /><Send /><ChatPageChip /><ModeProbe /></ChatStateAdapterProvider>)
  await loadBoundConversation()
  expect(screen.getByTestId('mode').textContent).toBe('mastery_path:p_c1')
  await removeFromCourse()
  // Same conversation, same page, still learning mode: only the path is gone.
  expect(screen.getByTestId('mode').textContent).toBe('mastery_path:none')
  expect(fixture.replace).not.toHaveBeenCalled()
  expect(fixture.push).not.toHaveBeenCalled()
  await act(async () => fireEvent.click(screen.getByText('Send')))
  expect(lastTurn()?.mastery_path_id ?? null).toBeNull()
  expect(lastTurn()?.workspace_mode).toBe('mastery_path')
})

it('learning side panel: a conversation outside a course says so; in a course it offers the conversation types', async () => {
  const { LearningPanelSection } = await import('@/features/ui-layout/tm/chat/LearningPanelSection')
  const onMode = vi.fn()
  const { rerender } = render(<LearningPanelSection course={null} />)
  expect(screen.getByText('Not in a course yet')).toBeInTheDocument()
  rerender(
    <LearningPanelSection
      course={{ mode: 'study', onMode, modeDisabled: false, progress: { done: 2, total: 5 }, outline: <p>outline</p> }}
    />,
  )
  const types = screen.getAllByRole('radio')
  expect(types).toHaveLength(3)
  expect(screen.getByText('2/5')).toBeInTheDocument()
  fireEvent.click(types[0])
  expect(onMode).toHaveBeenCalledWith('outline')
})
