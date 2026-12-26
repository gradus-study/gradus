// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The Gradus chat page: the composer's ＋ / mode / web search /
 * model controls, the course chip, the
 * locked notice's copy, and the command palette without the /space pages.
 * What the controls make a turn send is in tests/tm-chat-requests.spec.tsx.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import i18next from 'i18next'
import { MessageCircle } from 'lucide-react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { LockedFeatureNotice } from '@/components/access/RequireCapability'
import { CommandPalette } from '@/components/sidebar/CommandPalette'
import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'
import { ensureLanguage, initI18n } from '@/i18n/init'
import { invalidateClientCache } from '@/lib/client-cache'
import { COURSE_SESSION_CHANGED_EVENT, type Course, type CourseSessionView } from '@/lib/course-api'
import { invalidatePersonasCache } from '@/lib/personas-api'
import { updateRecoveryPrincipal } from '@/lib/recovery-principal'
import { applyWebSearchSwitch, webSearchToolOf } from '@/lib/web-search-tool'
import { jsonResponse, stubFetch, type RecordedFetch } from '@/tests/helpers/boundary'

initI18n('en')

const state = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  mobile: false,
  courses: [] as Course[],
  views: {} as Record<string, CourseSessionView>,
  personas: [] as Array<{ name: string; description: string; source: string; read_only: boolean }>,
  onCourseSession: null as ((sessionId: string) => Response | Promise<Response>) | null,
  onUnbind: null as ((sessionId: string) => Response | Promise<Response>) | null,
  sessions: [] as Array<Record<string, unknown>>,
  searchResults: [] as Array<Record<string, unknown>>,
}))

// Dynamic matchMedia stub installed before `useDevice` caches its MediaQueryLists.
const mediaListeners = new Set<() => void>()
Object.defineProperty(window, 'matchMedia', {
  configurable: true,
  writable: true,
  value: (query: string) =>
    ({
      get matches() {
        return query.includes('max-width') ? state.mobile : !state.mobile
      },
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: (_type: string, listener: () => void) => mediaListeners.add(listener),
      removeEventListener: (_type: string, listener: () => void) => mediaListeners.delete(listener),
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList,
})

function setMobile(next: boolean) {
  state.mobile = next
  mediaListeners.forEach((listener) => listener())
}

vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: state.push, replace: state.replace }),
}))

const { GradusControls, ModeControl, PersonaControl, PlusMenu } = await import(
  '@/features/ui-layout/tm/composer/ComposerControls'
)
const { CourseChip } = await import('@/features/ui-layout/tm/course/CourseChip')
const { chipCourse, courseChoices, useLeaveCourse } = await import('@/features/ui-layout/tm/course/course-choices')

const course = (course_id: string, name: string, extra: Partial<Course> = {}): Course => ({
  course_id,
  discipline: 'math',
  discipline_sub: '',
  canonical_name: name,
  aliases: [],
  path_id: `p_${course_id}`,
  path_status: 'final',
  kind: 'multi_book',
  books: [],
  status: 'active',
  origin: 'user_create',
  revision: 1,
  created_at: 0,
  updated_at: 0,
  outline_prompted_at: null,
  ...extra,
})
const binding = (session_id: string, course_id: string, bindingState: 'bound' | 'pending' | 'declined' = 'bound') => ({
  binding_id: `b_${session_id}`, session_id, course_id, state: bindingState, source: 'jev_auto', confirmed: false,
  origin_turn_id: 't1', created_at: 0, resolved_at: null, ended_at: null,
})
const view = (sessionId: string, courseId: string | null, bindingState: 'bound' | 'pending' | 'declined' = 'bound', proposals: CourseSessionView['proposals'] = []): CourseSessionView => ({
  binding: courseId ? binding(sessionId, courseId, bindingState) : null,
  course: courseId ? state.courses.find(item => item.course_id === courseId) ?? null : null,
  proposals,
})

const noop = () => {}
const plus = { onAttach: noop, onHistory: noop, onQuestionBank: noop }

let recorded: RecordedFetch[] = []

class StubSocket extends EventTarget {
  static OPEN = 1
  readyState = 1
  send() {}
  close() {}
}

beforeEach(() => {
  initI18n('en')
  window.history.replaceState(null, '', '/chat')
  invalidateClientCache('')
  invalidatePersonasCache()
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  state.push.mockReset()
  state.replace.mockReset()
  setMobile(false)
  state.courses = []
  state.views = {}
  state.personas = []
  state.onCourseSession = null
  state.onUnbind = null
  state.sessions = []
  state.searchResults = []

  vi.stubGlobal('WebSocket', StubSocket)

  const stub = stubFetch(async (request) => {
    if (request.pathname === '/api/courses' && request.method === 'GET') {
      return jsonResponse({ courses: state.courses })
    }
    const unbindMatch = /^\/api\/courses\/sessions\/([^/]+)\/unbind$/.exec(request.pathname)
    if (unbindMatch && request.method === 'POST') {
      const sessionId = decodeURIComponent(unbindMatch[1])
      if (state.onUnbind) return state.onUnbind(sessionId)
      return jsonResponse({ unbound: true, previous_course_id: 'c1', binding: null })
    }
    const courseSessionMatch = /^\/api\/courses\/sessions\/([^/]+)$/.exec(request.pathname)
    if (courseSessionMatch) {
      const sessionId = decodeURIComponent(courseSessionMatch[1])
      if (request.method === 'GET') {
        if (state.onCourseSession) return state.onCourseSession(sessionId)
        return jsonResponse(state.views[sessionId] ?? { binding: null, course: null, proposals: [] })
      }
      if (request.method === 'PUT') {
        return jsonResponse({
          binding: binding(sessionId, (request.json() as { course_id: string }).course_id),
          backfilled_rows: 0,
          mastery_rows_left_on_previous_path: 0,
        })
      }
    }
    if (request.pathname === '/api/personas' && request.method === 'GET') {
      return jsonResponse({ personas: state.personas })
    }
    if (request.pathname === '/api/sessions' && request.method === 'GET') {
      return jsonResponse({ sessions: state.sessions })
    }
    if (request.pathname === '/api/sessions/search' && request.method === 'GET') {
      return jsonResponse({
        sessions: state.searchResults,
        total: state.searchResults.length,
        limit: Number(request.searchParams.get('limit') ?? 50),
        offset: Number(request.searchParams.get('offset') ?? 0),
      })
    }
    if (request.pathname === '/api/sessions/s1' && request.method === 'GET') {
      return jsonResponse({
        id: 's1',
        session_id: 's1',
        title: 'Limits',
        created_at: 1,
        updated_at: 1,
        status: 'completed',
        messages: [],
        preferences: { mastery_path_id: 'p_c1', workspace_mode: 'mastery_path', capability: 'tm_mastery' },
      })
    }
    if (request.pathname === '/api/sessions/capabilities') {
      return jsonResponse({ submission_replacement: false })
    }
    if (request.pathname === '/api/question-notebook/materials') {
      return jsonResponse([])
    }
    if (request.pathname === '/api/question-notebook/entries') {
      const isCorrect = request.searchParams.get('is_correct')
      const items =
        isCorrect === 'false'
          ? []
          : [
              {
                id: 7,
                question: '求极限 lim (1−cos x)/x²',
                session_title: '',
                is_correct: true,
                difficulty: '',
                bookmarked: false,
                user_answer: '',
                material_title: '高等数学',
                section_title: '第1章',
              },
            ]
      return jsonResponse({ items, total: items.length })
    }
    if (request.pathname === '/api/capabilities/registered') {
      return jsonResponse({ capabilities: [{ id: 'chat', available: true }] })
    }
    if (request.pathname === '/api/dashboard/learning-index') {
      return jsonResponse({ sources: { mastery: [], practice: [] }, failed: [] })
    }
    return undefined
  })
  recorded = stub.calls
})

afterEach(() => {
  vi.unstubAllGlobals()
})

const courseListCalls = () => recorded.filter((c) => c.pathname === '/api/courses' && c.method === 'GET')
const courseSessionGetCalls = () =>
  recorded.filter((c) => /^\/api\/courses\/sessions\/[^/]+$/.test(c.pathname) && c.method === 'GET')
const putBindingCalls = () =>
  recorded.filter((c) => /^\/api\/courses\/sessions\/[^/]+$/.test(c.pathname) && c.method === 'PUT')
const unbindCalls = () =>
  recorded.filter((c) => /^\/api\/courses\/sessions\/[^/]+\/unbind$/.test(c.pathname) && c.method === 'POST')
const personaListCalls = () => recorded.filter((c) => c.pathname === '/api/personas' && c.method === 'GET')

describe('composer controls', () => {
  it('toolbar order: ＋, mode, persona — no web search button', () => {
    const { container } = render(
      <GradusControls
        options={{ mode: 'normal', onModeChange: noop, webSearch: { on: true, onChange: noop }, persona: { value: '', onChange: noop } }}
        plus={plus}
      />,
    )
    const buttons = [...container.querySelectorAll('button')].map(button => button.getAttribute('aria-label'))
    expect(buttons).toEqual(['Add', 'Chat mode: Normal mode', 'Persona: Default'])
    expect(screen.queryByRole('button', { name: 'Web search' })).toBeNull()
  })

  it('web search is a switch inside ＋, showing its state; it stays open when flipped', () => {
    const onChange = vi.fn()
    render(<GradusControls options={{ mode: 'normal', webSearch: { on: true, onChange } }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    const item = screen.getByRole('menuitemcheckbox', { name: 'Web search' })
    expect(item).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(item)
    expect(onChange).toHaveBeenCalledWith(false)
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('learning mode: no web search switch in ＋', () => {
    render(<GradusControls options={{ mode: 'learning', onModeChange: noop, webSearch: { on: true, onChange: noop } }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.queryByRole('menuitemcheckbox', { name: 'Web search' })).toBeNull()
  })

  it('no switch where web search is not available', () => {
    render(<GradusControls options={{ mode: 'normal', webSearch: null }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.queryByRole('menuitemcheckbox', { name: 'Web search' })).toBeNull()
  })

  it('the persona menu lists the personas, checks the current one, and reports a choice', async () => {
    state.personas = [
      { name: '简洁助教', description: '短句，先给结论', source: 'user', read_only: false },
      { name: '苏格拉底', description: '多提问', source: 'admin', read_only: true },
    ]
    const onChange = vi.fn()
    render(<PersonaControl value="简洁助教" onChange={onChange} />)
    // The chip names the persona from the list (the stored value is an id),
    // so it shows the name once the list has loaded.
    fireEvent.click(await screen.findByRole('button', { name: 'Persona: 简洁助教' }))
    await waitFor(() => expect(screen.getAllByRole('menuitemradio')).toHaveLength(3))
    const items = screen.getAllByRole('menuitemradio')
    expect(items.map(item => item.querySelector('.tm-persona-label')?.textContent)).toEqual(['Default', '简洁助教', '苏格拉底'])
    expect(items[1]).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(items[1])
    expect(screen.getByRole('menuitem', { name: 'Manage personas' })).toHaveAttribute('href', '/space/personas')
    fireEvent.click(items[0])
    expect(onChange).toHaveBeenCalledWith('')
  })

  it('learning mode: the persona chip is greyed but opens to say why', () => {
    const reason = "Learning mode uses the tutor's own voice for now."
    render(<PersonaControl value="" disabledReason={reason} />)
    const chip = screen.getByRole('button', { name: 'Persona: Default' })
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(chip).not.toHaveAttribute('aria-haspopup')
    fireEvent.click(chip)
    expect(screen.getByRole('dialog', { name: 'Persona' })).toHaveTextContent(reason)
    expect(personaListCalls()).toHaveLength(0)
    fireEvent.keyDown(chip, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('a started conversation shows its mode as a static label, not a menu', () => {
    render(<ModeControl mode="learning" />)
    // The label reads the same as the chip but offers no control.
    const chip = screen.getByText('Learning mode').closest('.tm-composer-mode') as HTMLElement
    expect(chip).not.toBeNull()
    expect(chip.tagName).toBe('SPAN')
    expect(chip).toHaveAttribute('aria-label', 'Chat mode: Learning mode')
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(chip).not.toHaveAttribute('aria-haspopup')
    expect(screen.queryByRole('button')).toBeNull()
    fireEvent.click(chip)
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('the mode menu: radio items, the current one checked and focused; choosing the other reports it', () => {
    const onModeChange = vi.fn()
    render(<ModeControl mode="normal" onModeChange={onModeChange} />)
    fireEvent.click(screen.getByRole('button', { name: /^Chat mode:/ }))
    const menu = screen.getByRole('menu')
    const items = within(menu).getAllByRole('menuitemradio')
    expect(items.map(item => item.textContent)).toEqual([
      'Normal mode',
      'Learning mode',
    ])
    // Two choices, nothing else: no per-item hints, no closing note.
    expect(within(menu).getAllByRole('menuitemradio')).toHaveLength(2)
    expect([...menu.children].every(child => child.getAttribute('role') === 'menuitemradio')).toBe(true)
    expect(items[0]).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(items[0])
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })
    expect(document.activeElement).toBe(items[1])
    fireEvent.click(items[1])
    expect(onModeChange).toHaveBeenCalledWith('learning')
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('Escape closes the menu and returns focus to its button', () => {
    render(<ModeControl mode="normal" onModeChange={noop} />)
    const trigger = screen.getByRole('button', { name: /^Chat mode:/ })
    fireEvent.click(trigger)
    fireEvent.keyDown(screen.getAllByRole('menuitemradio')[0], { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(trigger)
  })

  it('on a phone the menus are bottom sheets over a scrim', () => {
    setMobile(true)
    render(<ModeControl mode="normal" onModeChange={noop} />)
    fireEvent.click(screen.getByRole('button', { name: /^Chat mode:/ }))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveClass('is-sheet')
    expect(document.activeElement).toBe(within(menu).getAllByRole('menuitemradio')[0])
    fireEvent.pointerDown(document.querySelector('.tm-sheet-scrim')!)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the ＋ menu: upload, knowledge bases, the two references; dividers are separators', () => {
    const onHistory = vi.fn()
    render(<PlusMenu {...plus} onHistory={onHistory} knowledge={{ bases: [{ name: 'Physics' }], selected: [], onToggle: noop }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    const menu = screen.getByRole('menu')
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'Upload file',
      'Knowledge bases',
      'Refer to a chat',
      'Refer to the question bank',
    ])
    expect(within(menu).getAllByRole('separator')).toHaveLength(1)
    // The menu holds nothing but its items and separators.
    expect([...menu.children].every(child => /^(menuitem|separator)/.test(child.getAttribute('role') ?? ''))).toBe(true)
    fireEvent.click(screen.getByRole('menuitem', { name: 'Refer to a chat' }))
    expect(onHistory).toHaveBeenCalled()
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the knowledge submenu: → opens it, ← and Escape go back to 「知识库」', () => {
    const onToggle = vi.fn()
    render(<PlusMenu {...plus} knowledge={{ bases: [{ name: 'Physics' }], selected: ['Physics'], onToggle }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    const entry = screen.getByRole('menuitem', { name: /Knowledge bases/ })
    entry.focus()
    fireEvent.keyDown(entry, { key: 'ArrowRight' })
    const base = screen.getByRole('menuitemcheckbox', { name: 'Physics' })
    expect(base).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(base)
    fireEvent.click(base)
    expect(onToggle).toHaveBeenCalledWith('Physics')
    fireEvent.keyDown(base, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    fireEvent.keyDown(document.activeElement!, { key: 'Enter' })
    fireEvent.click(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
    fireEvent.keyDown(screen.getByRole('menuitemcheckbox', { name: 'Physics' }), { key: 'Escape' })
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: /Knowledge bases/ }))
  })

  it('no knowledge entry without knowledge bases', () => {
    render(<PlusMenu {...plus} knowledge={{ bases: [], selected: [], onToggle: noop }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Add' }))
    expect(screen.queryByRole('menuitem', { name: /Knowledge bases/ })).toBeNull()
  })
})

describe('web search switch', () => {
  it('is available only when the tool is granted and configured', () => {
    expect(webSearchToolOf({ tools: [{ name: 'web_search', toggleable: true, available: true }], enabled_optional_tools: ['web_search'] }))
      .toEqual({ available: true, enabled: true })
    expect(webSearchToolOf({ tools: [{ name: 'web_search', toggleable: true, available: false }], enabled_optional_tools: [] }))
      .toEqual({ available: false, enabled: false })
    expect(webSearchToolOf({ tools: [], enabled_optional_tools: [] }).available).toBe(false)
    expect(webSearchToolOf(null).available).toBe(false)
  })

  it('overrides web search alone, within what the mode allows', () => {
    expect(applyWebSearchSwitch(['reason'], true, ['reason', 'web_search'])).toEqual(['reason', 'web_search'])
    expect(applyWebSearchSwitch(['web_search', 'reason'], false, ['reason', 'web_search'])).toEqual(['reason'])
    expect(applyWebSearchSwitch(['reason'], true, ['reason'])).toEqual(['reason'])
    expect(applyWebSearchSwitch(['web_search'], null, ['web_search'])).toEqual(['web_search'])
  })
})

describe('course choices', () => {
  it('offers active courses out of planning', () => {
    const list = [course('c1', '高等数学'), course('c2', '生理学', { path_status: 'designing' }), course('c3', '旧课', { status: 'archived' })]
    expect(courseChoices(list).map(item => item.canonical_name)).toEqual(['高等数学'])
  })

  it('reads the binding, not the course map', () => {
    state.courses = [course('c1', '高等数学')]
    const courses = state.courses
    expect(chipCourse({ view: view('s1', 'c1'), courses, sessionId: 's1' })).toMatchObject({ state: 'bound', course: { course_id: 'c1' } })
    // A path-only conversation (no binding row) is not in a course.
    expect(chipCourse({ view: view('s2', null), courses, sessionId: 's2', pathId: 'p_c1' })).toEqual({ state: 'none', course: null, proposalId: undefined })
    // A pending binding answers its open proposal.
    const proposal = { proposal_id: 'prop_1', status: 'open' } as CourseSessionView['proposals'][number]
    expect(chipCourse({ view: view('s3', 'c1', 'pending', [proposal]), courses, sessionId: 's3' })).toMatchObject({ state: 'pending', course: null, proposalId: 'prop_1' })
    // A conversation not created yet: the course whose page it is on.
    expect(chipCourse({ view: null, courses, sessionId: null, pathId: 'p_c1' }).course?.course_id).toBe('c1')
  })
})

describe('course chip', () => {
  const twoCourses = () => {
    state.courses = [course('c1', '高等数学'), course('c2', '线性代数')]
    state.views = { s1: view('s1', 'c1') }
  }

  it('is not shown when there is nothing to choose', async () => {
    const { container } = render(<CourseChip sessionId={null} />)
    await waitFor(() => expect(courseListCalls().length).toBeGreaterThan(0))
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the course chip to an ordinary account', async () => {
    twoCourses()
    const { container } = render(<CourseChip sessionId="s1" />)
    expect(await screen.findByRole('button', { name: /高等数学/ })).toBeTruthy()
    expect(container).not.toBeEmptyDOMElement()
    expect(courseListCalls().length).toBeGreaterThan(0)
    expect(courseSessionGetCalls().length).toBeGreaterThan(0)
  })

  it('a new chat: choosing a course starts a learning conversation in it, in place; focus moves into the menu', async () => {
    twoCourses()
    const onStartInCourse = vi.fn()
    render(<CourseChip sessionId={null} onStartInCourse={onStartInCourse} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Choose course' }))
    const items = screen.getAllByRole('menuitemradio')
    expect(document.activeElement).toBe(items[0])
    expect(items.map(item => item.textContent)).toEqual(['高等数学', '线性代数'])
    expect(screen.queryByRole('menuitem', { name: 'Remove from course' })).toBeNull()
    fireEvent.click(items[1])
    expect(onStartInCourse).toHaveBeenCalledWith(expect.objectContaining({ course_id: 'c2', path_id: 'p_c2' }))
    // The page switches in place: no navigation.
    expect(state.push).not.toHaveBeenCalled()
    expect(state.replace).not.toHaveBeenCalled()
    expect(putBindingCalls()).toHaveLength(0)
  })

  it('a new conversation opened in a course: choosing it again takes it out', async () => {
    twoCourses()
    const onClearNew = vi.fn()
    render(<CourseChip sessionId={null} pathId="p_c1" onClearNew={onClearNew} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Course: 高等数学' }))
    const current = screen.getByRole('menuitemradio', { name: '高等数学' })
    expect(current).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(current)
    fireEvent.click(current)
    expect(onClearNew).toHaveBeenCalled()
  })

  it('a bound conversation: "remove from course" unbinds it', async () => {
    twoCourses()
    const onRemoved = vi.fn()
    render(<CourseChip sessionId="s1" onRemoved={onRemoved} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Course: 高等数学' }))
    const menu = screen.getByRole('menu')
    expect(within(menu).getByRole('separator')).toBeInTheDocument()
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
    })
    expect(unbindCalls().map((c) => c.pathname)).toEqual(['/api/courses/sessions/s1/unbind'])
    expect(onRemoved).toHaveBeenCalledWith('s1')
  })

  it('a path-only conversation (no binding): no "remove", and filing it resolves', async () => {
    twoCourses()
    // The sidebar's map files it under 高等数学 by its path; the binding says otherwise.
    state.views = { legacy: view('legacy', null) }
    render(<CourseChip sessionId="legacy" pathId="p_c1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Choose course' }))
    expect(screen.queryByRole('menuitem', { name: 'Remove from course' })).toBeNull()
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '高等数学' }))
    })
    expect(putBindingCalls()).toHaveLength(1)
    expect(putBindingCalls()[0].pathname).toBe('/api/courses/sessions/legacy')
    expect(putBindingCalls()[0].json()).toEqual({ course_id: 'c1', mode: 'resolve' })
  })

  it('a pending binding is resolved with its open proposal', async () => {
    twoCourses()
    state.views = { s5: view('s5', 'c1', 'pending', [{ proposal_id: 'prop_9', status: 'open' } as CourseSessionView['proposals'][number]]) }
    render(<CourseChip sessionId="s5" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Choose course' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '线性代数' }))
    })
    expect(putBindingCalls()).toHaveLength(1)
    expect(putBindingCalls()[0].pathname).toBe('/api/courses/sessions/s5')
    expect(putBindingCalls()[0].json()).toEqual({ course_id: 'c2', mode: 'resolve', proposal_id: 'prop_9' })
  })

  it('moving a bound conversation corrects the binding and reports the new course, in place', async () => {
    twoCourses()
    const onBound = vi.fn()
    render(<CourseChip sessionId="s1" onBound={onBound} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Course: 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '线性代数' }))
    })
    expect(putBindingCalls()).toHaveLength(1)
    expect(putBindingCalls()[0].pathname).toBe('/api/courses/sessions/s1')
    expect(putBindingCalls()[0].json()).toEqual({ course_id: 'c2', mode: 'correct' })
    expect(onBound).toHaveBeenCalledWith(expect.objectContaining({ course_id: 'c2', path_id: 'p_c2' }))
    expect(state.replace).not.toHaveBeenCalled()
    expect(state.push).not.toHaveBeenCalled()
  })

  it('an unbind that changed nothing says so in place and goes nowhere', async () => {
    twoCourses()
    state.onUnbind = () => jsonResponse({ unbound: false, previous_course_id: null, binding: null })
    const onRemoved = vi.fn()
    render(<CourseChip sessionId="s1" onRemoved={onRemoved} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Course: 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
    })
    expect(onRemoved).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('This chat is no longer in the course.')
    // Status and alerts sit beside the menu, not inside it.
    expect(within(screen.getByRole('menu')).queryByRole('alert')).toBeNull()
  })

  it('says why a change failed and keeps the menu open', async () => {
    twoCourses()
    state.onUnbind = () => jsonResponse({ detail: { code: 'turn_running', message: '' } }, 409)
    render(<CourseChip sessionId="s1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Course: 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
    })
    expect(screen.getByRole('alert')).toHaveTextContent('The tutor is still answering. Try again when the turn ends.')
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('reads the binding again when a request changes a conversation’s course', async () => {
    twoCourses()
    render(<CourseChip sessionId="s1" />)
    await screen.findByRole('button', { name: 'Course: 高等数学' })
    state.views = { s1: view('s1', null) }
    await act(async () => {
      window.dispatchEvent(new CustomEvent(COURSE_SESSION_CHANGED_EVENT, { detail: { sessionId: 's1' } }))
    })
    await screen.findByRole('button', { name: 'Choose course' })
  })

  it('switching conversations: never shows or acts on the previous one', async () => {
    twoCourses()
    state.views = { a: view('a', 'c1'), b: view('b', null) }
    let resolveB: (value: Response) => void = noop
    const { rerender } = render(<CourseChip sessionId="a" />)
    await screen.findByRole('button', { name: 'Course: 高等数学' })
    state.onCourseSession = (sessionId) =>
      sessionId === 'b'
        ? new Promise((resolve) => { resolveB = resolve })
        : jsonResponse(state.views[sessionId] ?? { binding: null, course: null, proposals: [] })
    rerender(<CourseChip sessionId="b" />)
    // While b's binding loads, a's course is not shown (nothing to act on).
    expect(screen.queryByRole('button', { name: 'Course: 高等数学' })).toBeNull()
    await act(async () => resolveB(jsonResponse(view('b', null))))
    fireEvent.click(await screen.findByRole('button', { name: 'Choose course' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '线性代数' }))
    })
    expect(putBindingCalls()).toHaveLength(1)
    expect(putBindingCalls()[0].pathname).toBe('/api/courses/sessions/b')
    expect(putBindingCalls()[0].json()).toEqual({ course_id: 'c2', mode: 'resolve' })
  })

  it('learning mode: removing clears the course path and the conversation stays where it is', async () => {
    twoCourses()
    function Chip() {
      const { state: chatState, loadSession } = useChatStateAdapter()
      const leaveCourse = useLeaveCourse()
      return (
        <>
          <button onClick={() => void loadSession('s1')}>Load</button>
          <span data-testid="path-id">{chatState.masteryPathId ?? 'none'}</span>
          <CourseChip sessionId="s1" onRemoved={leaveCourse} />
        </>
      )
    }
    render(<ChatStateAdapterProvider><Chip /></ChatStateAdapterProvider>)
    await act(async () => fireEvent.click(screen.getByText('Load')))
    await waitFor(() => expect(screen.getByTestId('path-id')).toHaveTextContent('p_c1'))
    fireEvent.click(await screen.findByRole('button', { name: 'Course: 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'Remove from course' }))
    })
    expect(screen.getByTestId('path-id')).toHaveTextContent('none')
    expect(state.replace).not.toHaveBeenCalled()
    expect(state.push).not.toHaveBeenCalled()
  })
})

describe('reference panels', () => {
  const anchor = { current: document.createElement('div') }
  const session = (id: string, title: string, count: number) => ({
    id, session_id: id, title, created_at: 1, updated_at: 1_794_800_000, message_count: count, last_message: '',
  })

  beforeEach(() => {
    state.sessions = [
      session('a', '根轨迹的画法', 6),
      session('b', '题库导入检查', 2),
      session('cur', '这一段', 4),
    ]
    state.searchResults = [session('b', '题库导入检查', 2)]
  })

  it('history: one column without the current chat; choose, apply, and the panel reports the choice', async () => {
    const { HistoryReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    const onApply = vi.fn()
    const onClose = vi.fn()
    render(<HistoryReferencePanel open onClose={onClose} onApply={onApply} anchorRef={anchor} currentSessionId="cur" />)
    const dialog = await screen.findByRole('dialog', { name: 'Refer to a chat' })
    const boxes = await within(dialog).findAllByRole('checkbox')
    expect(boxes).toHaveLength(2)
    expect(within(dialog).getByText('题库导入检查').closest('.tm-ref-row')).toHaveTextContent('2 messages')
    const apply = within(dialog).getByRole('button', { name: 'Refer' })
    expect(apply).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(boxes[1])
    fireEvent.click(within(dialog).getByRole('button', { name: 'Refer to 1' }))
    expect(onApply).toHaveBeenCalledWith([{ sessionId: 'b', title: '题库导入检查' }])
    expect(onClose).toHaveBeenCalled()
  })

  it('history: the search field takes focus, and searching asks the server', async () => {
    const { HistoryReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    render(<HistoryReferencePanel open onClose={noop} onApply={noop} anchorRef={anchor} />)
    const field = await screen.findByRole('searchbox', { name: 'Search' })
    expect(document.activeElement).toBe(field)
    fireEvent.change(field, { target: { value: '题库' } })
    await waitFor(() =>
      expect(
        recorded.some(
          (call) =>
            call.pathname === '/api/sessions/search' &&
            call.searchParams.get('q') === '题库' &&
            call.searchParams.get('limit') === '50' &&
            call.searchParams.get('offset') === '0',
        ),
      ).toBe(true),
    )
  })

  it('question bank: switching filters keeps the same list area and says when a filter is empty', async () => {
    const { QuestionBankReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    render(<QuestionBankReferencePanel open onClose={noop} onApply={noop} anchorRef={anchor} />)
    const dialog = await screen.findByRole('dialog', { name: 'Refer to the question bank' })
    await within(dialog).findByText('求极限 lim (1−cos x)/x²')
    const list = dialog.querySelector('.tm-ref-list')
    fireEvent.click(within(dialog).getByRole('radio', { name: 'Wrong' }))
    expect(await within(dialog).findByText('No wrong answers')).toBeInTheDocument()
    expect(dialog.querySelector('.tm-ref-list')).toBe(list)
    expect(within(dialog).getByRole('radio', { name: 'Wrong' })).toHaveAttribute('aria-checked', 'true')
  })

  it('closing keeps the selection; Escape closes', async () => {
    const { QuestionBankReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    const onClose = vi.fn()
    const { rerender } = render(<QuestionBankReferencePanel open onClose={onClose} onApply={noop} anchorRef={anchor} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: /求极限/ }))
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onClose).toHaveBeenCalled()
    rerender(<QuestionBankReferencePanel open={false} onClose={onClose} onApply={noop} anchorRef={anchor} />)
    rerender(<QuestionBankReferencePanel open onClose={onClose} onApply={noop} anchorRef={anchor} />)
    expect(await screen.findByRole('checkbox', { name: /求极限/ })).toBeChecked()
  })
})

describe('sidebar entry on a learning conversation', () => {
  it('"My learning" is current on the learning pages, not in a learning conversation (on /chat)', async () => {
    const { isEntryActive } = await import('@/features/ui-layout/tm/shell-entries')
    expect(isEntryActive('/learning', '/learning')).toBe(true)
    expect(isEntryActive('/learning/mastery', '/learning')).toBe(true)
    expect(isEntryActive('/learning/mastery/p1', '/learning')).toBe(true)
    expect(isEntryActive('/chat', '/learning')).toBe(false)
    expect(isEntryActive('/chat/s1', '/learning')).toBe(false)
  })
})

describe('locked notice', () => {
  it('reads one whole translated sentence (no untranslated model phrase)', async () => {
    await ensureLanguage('zh')
    await i18next.changeLanguage('zh')
    const view = render(<LockedFeatureNotice capability="llm" />)
    try {
      expect(screen.getByText('你的账户还没有分配对话模型，请联系管理员开通。')).toBeInTheDocument()
      expect(document.body.textContent).not.toMatch(/LLM/)
    } finally {
      view.unmount()
      await i18next.changeLanguage('en')
    }
  })
})

describe('command palette', () => {
  it('leaves out the /space resource pages when the shell does not offer them', async () => {
    Element.prototype.scrollIntoView = () => {}
    const categories = [{ id: 'learning', label: 'My learning', icon: MessageCircle, href: '/learning' }]
    const palette = (resources?: boolean) => (
      <CommandPalette
        open
        onClose={noop}
        categories={categories}
        sessions={[]}
        onNewChat={noop}
        {...(resources === undefined ? {} : { resources })}
      />
    )
    const { rerender } = render(palette())
    await act(async () => {})
    // The MCP page's row reads "MCP Services" / "MCP 服务" (whichever i18n is loaded).
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'mcp' } })
    expect(screen.getByText(/MCP/)).toBeInTheDocument()
    rerender(palette(false))
    expect(screen.queryByText(/MCP/)).toBeNull()
  })
})
