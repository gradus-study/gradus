// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The Gradus chat page: the composer's ＋ / mode / web search /
 * model controls, the course chip, the
 * locked notice's copy, and the command palette without the /space pages.
 * What the controls make a turn send is in tests/tm-chat-requests.spec.tsx.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MessageCircle } from 'lucide-react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Course, CourseSessionView } from '@/lib/course-api'

const state = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  setMasteryPathId: vi.fn(),
  selectedSession: 's1' as string | null,
  layout: 'tm',
  mobile: false,
  courses: [] as Course[],
  views: {} as Record<string, CourseSessionView>,
}))
const api = vi.hoisted(() => ({
  putCourseBinding: vi.fn(),
  unbindCourse: vi.fn(),
  listCourses: vi.fn(),
  getCourseSession: vi.fn(),
  listPersonas: vi.fn(),
}))

vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: state.push, replace: state.replace }),
}))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, values?: Record<string, unknown>) => (values ? `${key} ${Object.values(values).join(' ')}` : key),
    i18n: { language: 'en' },
  }),
}))
vi.mock('@/hooks/useAuthStatus', () => ({
}))
vi.mock('@/hooks/useUiLayout', () => ({ useUiLayout: () => state.layout }))
vi.mock('@/hooks/useDevice', () => ({ useDevice: () => ({ isMobile: state.mobile }) }))
vi.mock('@/features/chat/ChatStateAdapter', () => ({
  useChatStateAdapter: () => ({
    state: { sessionId: state.selectedSession },
    setMasteryPathId: state.setMasteryPathId,
  }),
}))
vi.mock('@/lib/course-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/course-api')>()),
  ...api,
}))
vi.mock('@/lib/personas-api', () => ({ listPersonas: api.listPersonas }))
const data = vi.hoisted(() => ({
  listSessions: vi.fn(),
  searchSessions: vi.fn(),
  getNotebook: vi.fn(),
  listNotebookEntries: vi.fn(),
  listQuestionBankMaterials: vi.fn(),
}))
vi.mock('@/lib/session-api', () => ({ listSessions: data.listSessions, searchSessions: data.searchSessions }))
vi.mock('@/lib/notebook-api', () => ({
  getNotebook: data.getNotebook,
  listNotebookEntries: data.listNotebookEntries,
  listQuestionBankMaterials: data.listQuestionBankMaterials,
}))
vi.mock('@/core/workspace', () => ({
  activeWorkspaceId: () => '',
  scopedUrl: (path: string) => path,
}))
vi.mock('@/lib/workspace-scope', () => ({
  activeWorkspaceId: () => '',
  scopedUrl: (path: string) => path,
  navigateTask: (href: string, push: (href: string) => void) => push(href),
}))

const { GradusControls, ModeControl, PersonaControl, PlusMenu } = await import(
  '@/features/ui-layout/tm/composer/ComposerControls'
)
const { CourseChip } = await import('@/features/ui-layout/tm/course/CourseChip')
const { chipCourse, courseChoices, useLeaveCourse } = await import('@/features/ui-layout/tm/course/course-choices')
const { applyWebSearchSwitch, webSearchToolOf } = await import('@/lib/web-search-tool')
const { CourseApiError, COURSE_SESSION_CHANGED_EVENT } = await import('@/lib/course-api')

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

beforeEach(() => {
  state.push.mockReset()
  state.replace.mockReset()
  state.setMasteryPathId.mockReset()
  state.selectedSession = 's1'
  state.layout = 'tm'
  state.mobile = false
  state.courses = []
  state.views = {}
  api.putCourseBinding.mockReset().mockResolvedValue({})
  api.unbindCourse.mockReset().mockResolvedValue({ unbound: true, previous_course_id: 'c1', binding: null })
  api.listCourses.mockReset().mockImplementation(async () => ({ courses: state.courses }))
  api.listPersonas.mockReset().mockResolvedValue([])
  api.getCourseSession.mockReset().mockImplementation(async (sessionId: string) =>
    state.views[sessionId] ?? { binding: null, course: null, proposals: [] })
})

describe('composer controls', () => {
  it('toolbar order: ＋, mode, persona — no web search button', () => {
    const { container } = render(
      <GradusControls
        options={{ mode: 'normal', onModeChange: noop, webSearch: { on: true, onChange: noop }, persona: { value: '', onChange: noop } }}
        plus={plus}
      />,
    )
    const buttons = [...container.querySelectorAll('button')].map(button => button.getAttribute('aria-label'))
    expect(buttons).toEqual(['shell.composer.add', 'shell.composer.modeLabel shell.composer.normalMode', 'shell.persona.chipLabel shell.persona.default'])
    expect(screen.queryByRole('button', { name: 'shell.composer.webSearch' })).toBeNull()
  })

  it('web search is a switch inside ＋, showing its state; it stays open when flipped', () => {
    const onChange = vi.fn()
    render(<GradusControls options={{ mode: 'normal', webSearch: { on: true, onChange } }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'shell.composer.add' }))
    const item = screen.getByRole('menuitemcheckbox', { name: 'shell.composer.webSearch' })
    expect(item).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(item)
    expect(onChange).toHaveBeenCalledWith(false)
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('learning mode: no web search switch in ＋', () => {
    render(<GradusControls options={{ mode: 'learning', onModeChange: noop, webSearch: { on: true, onChange: noop } }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'shell.composer.add' }))
    expect(screen.queryByRole('menuitemcheckbox', { name: 'shell.composer.webSearch' })).toBeNull()
  })

  it('no switch where web search is not available', () => {
    render(<GradusControls options={{ mode: 'normal', webSearch: null }} plus={plus} />)
    fireEvent.click(screen.getByRole('button', { name: 'shell.composer.add' }))
    expect(screen.queryByRole('menuitemcheckbox', { name: 'shell.composer.webSearch' })).toBeNull()
  })

  it('the persona menu lists the personas, checks the current one, and reports a choice', async () => {
    api.listPersonas.mockResolvedValue([
      { name: '简洁助教', description: '短句，先给结论', source: 'user', read_only: false },
      { name: '苏格拉底', description: '多提问', source: 'builtin', read_only: true },
    ])
    const onChange = vi.fn()
    render(<PersonaControl value="简洁助教" onChange={onChange} />)
    // The chip names the persona from the list (the stored value is an id),
    // so it shows the name once the list has loaded.
    await act(async () => {})
    fireEvent.click(await screen.findByRole('button', { name: 'shell.persona.chipLabel 简洁助教' }))
    await waitFor(() => expect(screen.getAllByRole('menuitemradio')).toHaveLength(3))
    const items = screen.getAllByRole('menuitemradio')
    expect(items.map(item => item.querySelector('.tm-persona-label')?.textContent)).toEqual(['shell.persona.default', '简洁助教', '苏格拉底'])
    expect(items[1]).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(items[1])
    expect(screen.getByRole('menuitem', { name: 'shell.persona.manage' })).toHaveAttribute('href', '/space/personas')
    fireEvent.click(items[0])
    expect(onChange).toHaveBeenCalledWith('')
  })

  it('learning mode: the persona chip is greyed but opens to say why', () => {
    render(<PersonaControl value="" disabledReason="shell.persona.learningReason" />)
    const chip = screen.getByRole('button', { name: 'shell.persona.chipLabel shell.persona.default' })
    expect(chip).toHaveAttribute('aria-disabled', 'true')
    expect(chip).not.toHaveAttribute('aria-haspopup')
    fireEvent.click(chip)
    expect(screen.getByRole('dialog', { name: 'shell.persona.title' })).toHaveTextContent('shell.persona.learningReason')
    expect(api.listPersonas).not.toHaveBeenCalled()
    fireEvent.keyDown(chip, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('a started conversation shows its mode as a static label, not a menu', () => {
    render(<ModeControl mode="learning" />)
    // The label reads the same as the chip but offers no control.
    const chip = screen.getByText('shell.composer.learningMode').closest('.tm-composer-mode') as HTMLElement
    expect(chip).not.toBeNull()
    expect(chip.tagName).toBe('SPAN')
    expect(chip).toHaveAttribute('aria-label', 'shell.composer.modeLabel shell.composer.learningMode')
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
    fireEvent.click(screen.getByRole('button', { name: /shell.composer.modeLabel/ }))
    const menu = screen.getByRole('menu')
    const items = within(menu).getAllByRole('menuitemradio')
    expect(items.map(item => item.textContent)).toEqual([
      'shell.composer.normalMode',
      'shell.composer.learningMode',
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
    const trigger = screen.getByRole('button', { name: /shell.composer.modeLabel/ })
    fireEvent.click(trigger)
    fireEvent.keyDown(screen.getAllByRole('menuitemradio')[0], { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(document.activeElement).toBe(trigger)
  })

  it('on a phone the menus are bottom sheets over a scrim', () => {
    state.mobile = true
    render(<ModeControl mode="normal" onModeChange={noop} />)
    fireEvent.click(screen.getByRole('button', { name: /shell.composer.modeLabel/ }))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveClass('is-sheet')
    expect(document.activeElement).toBe(within(menu).getAllByRole('menuitemradio')[0])
    fireEvent.pointerDown(document.querySelector('.tm-sheet-scrim')!)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the ＋ menu: upload, knowledge bases, the two references; dividers are separators', () => {
    const onHistory = vi.fn()
    render(<PlusMenu {...plus} onHistory={onHistory} knowledge={{ bases: [{ name: 'Physics' }], selected: [], onToggle: noop }} />)
    fireEvent.click(screen.getByRole('button', { name: 'shell.composer.add' }))
    const menu = screen.getByRole('menu')
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'shell.composer.uploadFile',
      'shell.composer.knowledgeBases',
      'shell.composer.referChat',
      'shell.composer.referQuestionBank',
    ])
    expect(within(menu).getAllByRole('separator')).toHaveLength(1)
    // The menu holds nothing but its items and separators.
    expect([...menu.children].every(child => /^(menuitem|separator)/.test(child.getAttribute('role') ?? ''))).toBe(true)
    fireEvent.click(screen.getByRole('menuitem', { name: 'shell.composer.referChat' }))
    expect(onHistory).toHaveBeenCalled()
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('the knowledge submenu: → opens it, ← and Escape go back to 「知识库」', () => {
    const onToggle = vi.fn()
    render(<PlusMenu {...plus} knowledge={{ bases: [{ name: 'Physics' }], selected: ['Physics'], onToggle }} />)
    fireEvent.click(screen.getByRole('button', { name: 'shell.composer.add' }))
    const entry = screen.getByRole('menuitem', { name: /shell.composer.knowledgeBases/ })
    entry.focus()
    fireEvent.keyDown(entry, { key: 'ArrowRight' })
    const base = screen.getByRole('menuitemcheckbox', { name: 'Physics' })
    expect(base).toHaveAttribute('aria-checked', 'true')
    expect(document.activeElement).toBe(base)
    fireEvent.click(base)
    expect(onToggle).toHaveBeenCalledWith('Physics')
    fireEvent.keyDown(base, { key: 'ArrowLeft' })
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: /shell.composer.knowledgeBases/ }))
    fireEvent.keyDown(document.activeElement!, { key: 'Enter' })
    fireEvent.click(screen.getByRole('menuitem', { name: /shell.composer.knowledgeBases/ }))
    fireEvent.keyDown(screen.getByRole('menuitemcheckbox', { name: 'Physics' }), { key: 'Escape' })
    expect(screen.getByRole('menu')).toBeInTheDocument()
    expect(document.activeElement).toBe(screen.getByRole('menuitem', { name: /shell.composer.knowledgeBases/ }))
  })

  it('no knowledge entry without knowledge bases', () => {
    render(<PlusMenu {...plus} knowledge={{ bases: [], selected: [], onToggle: noop }} />)
    fireEvent.click(screen.getByRole('button', { name: 'shell.composer.add' }))
    expect(screen.queryByRole('menuitem', { name: /shell.composer.knowledgeBases/ })).toBeNull()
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
    await waitFor(() => expect(api.listCourses).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the course chip to an ordinary account', async () => {
    twoCourses()
    const { container } = render(<CourseChip sessionId="s1" />)
    expect(await screen.findByRole('button', { name: /高等数学/ })).toBeTruthy()
    expect(container).not.toBeEmptyDOMElement()
    expect(api.listCourses).toHaveBeenCalled()
    expect(api.getCourseSession).toHaveBeenCalled()
  })

  it('a new chat: choosing a course starts a learning conversation in it, in place; focus moves into the menu', async () => {
    twoCourses()
    const onStartInCourse = vi.fn()
    render(<CourseChip sessionId={null} onStartInCourse={onStartInCourse} />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.choose' }))
    const items = screen.getAllByRole('menuitemradio')
    expect(document.activeElement).toBe(items[0])
    expect(items.map(item => item.textContent)).toEqual(['高等数学', '线性代数'])
    expect(screen.queryByRole('menuitem', { name: 'shell.course.remove' })).toBeNull()
    fireEvent.click(items[1])
    expect(onStartInCourse).toHaveBeenCalledWith(expect.objectContaining({ course_id: 'c2', path_id: 'p_c2' }))
    // The page switches in place: no navigation.
    expect(state.push).not.toHaveBeenCalled()
    expect(state.replace).not.toHaveBeenCalled()
    expect(api.putCourseBinding).not.toHaveBeenCalled()
  })

  it('a new conversation opened in a course: choosing it again takes it out', async () => {
    twoCourses()
    const onClearNew = vi.fn()
    render(<CourseChip sessionId={null} pathId="p_c1" onClearNew={onClearNew} />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' }))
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
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' }))
    const menu = screen.getByRole('menu')
    expect(within(menu).getByRole('separator')).toBeInTheDocument()
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'shell.course.remove' }))
    })
    expect(api.unbindCourse).toHaveBeenCalledWith('s1')
    expect(onRemoved).toHaveBeenCalledWith('s1')
  })

  it('a path-only conversation (no binding): no "remove", and filing it resolves', async () => {
    twoCourses()
    // The sidebar's map files it under 高等数学 by its path; the binding says otherwise.
    state.views = { legacy: view('legacy', null) }
    render(<CourseChip sessionId="legacy" pathId="p_c1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.choose' }))
    expect(screen.queryByRole('menuitem', { name: 'shell.course.remove' })).toBeNull()
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '高等数学' }))
    })
    expect(api.putCourseBinding).toHaveBeenCalledWith('legacy', { course_id: 'c1', mode: 'resolve' })
  })

  it('a pending binding is resolved with its open proposal', async () => {
    twoCourses()
    state.views = { s5: view('s5', 'c1', 'pending', [{ proposal_id: 'prop_9', status: 'open' } as CourseSessionView['proposals'][number]]) }
    render(<CourseChip sessionId="s5" />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.choose' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '线性代数' }))
    })
    expect(api.putCourseBinding).toHaveBeenCalledWith('s5', { course_id: 'c2', mode: 'resolve', proposal_id: 'prop_9' })
  })

  it('moving a bound conversation corrects the binding and reports the new course, in place', async () => {
    twoCourses()
    const onBound = vi.fn()
    render(<CourseChip sessionId="s1" onBound={onBound} />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '线性代数' }))
    })
    expect(api.putCourseBinding).toHaveBeenCalledWith('s1', { course_id: 'c2', mode: 'correct' })
    expect(onBound).toHaveBeenCalledWith(expect.objectContaining({ course_id: 'c2', path_id: 'p_c2' }))
    expect(state.replace).not.toHaveBeenCalled()
    expect(state.push).not.toHaveBeenCalled()
  })

  it('an unbind that changed nothing says so in place and goes nowhere', async () => {
    twoCourses()
    api.unbindCourse.mockResolvedValueOnce({ unbound: false, previous_course_id: null, binding: null })
    const onRemoved = vi.fn()
    render(<CourseChip sessionId="s1" onRemoved={onRemoved} />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'shell.course.remove' }))
    })
    expect(onRemoved).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('shell.course.notInCourse')
    // Status and alerts sit beside the menu, not inside it.
    expect(within(screen.getByRole('menu')).queryByRole('alert')).toBeNull()
  })

  it('says why a change failed and keeps the menu open', async () => {
    twoCourses()
    api.unbindCourse.mockRejectedValueOnce(new CourseApiError('turn_running', 409, ''))
    render(<CourseChip sessionId="s1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'shell.course.remove' }))
    })
    expect(screen.getByRole('alert')).toHaveTextContent('The tutor is still answering. Try again when the turn ends.')
    expect(screen.getByRole('menu')).toBeInTheDocument()
  })

  it('reads the binding again when a request changes a conversation’s course', async () => {
    twoCourses()
    render(<CourseChip sessionId="s1" />)
    await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' })
    state.views = { s1: view('s1', null) }
    await act(async () => {
      window.dispatchEvent(new CustomEvent(COURSE_SESSION_CHANGED_EVENT, { detail: { sessionId: 's1' } }))
    })
    await screen.findByRole('button', { name: 'shell.course.choose' })
  })

  it('switching conversations: never shows or acts on the previous one', async () => {
    twoCourses()
    state.views = { a: view('a', 'c1'), b: view('b', null) }
    let resolveB: (value: CourseSessionView) => void = noop
    const { rerender } = render(<CourseChip sessionId="a" />)
    await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' })
    api.getCourseSession.mockImplementationOnce(() => new Promise(resolve => { resolveB = resolve }))
    rerender(<CourseChip sessionId="b" />)
    // While b's binding loads, a's course is not shown (nothing to act on).
    expect(screen.queryByRole('button', { name: 'shell.course.chipLabel 高等数学' })).toBeNull()
    await act(async () => resolveB(view('b', null)))
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.choose' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitemradio', { name: '线性代数' }))
    })
    expect(api.putCourseBinding).toHaveBeenCalledWith('b', { course_id: 'c2', mode: 'resolve' })
    expect(api.putCourseBinding).not.toHaveBeenCalledWith('a', expect.anything())
  })

  it('learning mode: removing clears the course path and the conversation stays where it is', async () => {
    twoCourses()
    function Chip() {
      const leaveCourse = useLeaveCourse()
      return <CourseChip sessionId="s1" onRemoved={leaveCourse} />
    }
    render(<Chip />)
    fireEvent.click(await screen.findByRole('button', { name: 'shell.course.chipLabel 高等数学' }))
    await act(async () => {
      fireEvent.click(screen.getByRole('menuitem', { name: 'shell.course.remove' }))
    })
    expect(state.setMasteryPathId).toHaveBeenCalledWith(null)
    expect(state.replace).not.toHaveBeenCalled()
    expect(state.push).not.toHaveBeenCalled()
  })
})

describe('reference panels', () => {
  const anchor = { current: document.createElement('div') }
  const reuse = (policy: Record<string, boolean>, setEveryTurn = vi.fn()) => ({ policy: policy as never, setEveryTurn })
  const session = (id: string, title: string, count: number) => ({
    id, session_id: id, title, created_at: 1, updated_at: 1_794_800_000, message_count: count, last_message: '',
  })

  beforeEach(() => {
    data.listSessions.mockReset().mockResolvedValue([session('a', '根轨迹的画法', 6), session('b', '题库导入检查', 2), session('cur', '这一段', 4)])
    data.searchSessions.mockReset().mockResolvedValue({ sessions: [session('b', '题库导入检查', 2)], total: 1, limit: 50, offset: 0 })
    data.getNotebook.mockReset().mockResolvedValue({
      id: 'nb1', name: '高数笔记',
      records: [{ id: 'r1', type: 'chat', title: 'ε-δ 三步写法', user_query: 'q', output: 'o', created_at: 1_794_800_000 }],
    })
    data.listQuestionBankMaterials.mockReset().mockResolvedValue([])
    data.listNotebookEntries.mockReset().mockImplementation(async (filter: { is_correct?: boolean; bookmarked?: boolean }) => ({
      items: filter.is_correct === false
        ? []
        : [{ id: 7, question: '求极限 lim (1−cos x)/x²', session_title: '', is_correct: true, difficulty: '', bookmarked: false, user_answer: '', material_title: '高等数学', section_title: '第1章' }],
      total: filter.is_correct === false ? 0 : 1,
    }))
  })

  it('history: one column without the current chat; choose, apply, and the panel reports the choice', async () => {
    const { HistoryReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    const onApply = vi.fn()
    const onClose = vi.fn()
    render(<HistoryReferencePanel open onClose={onClose} onApply={onApply} anchorRef={anchor} currentSessionId="cur" />)
    const dialog = await screen.findByRole('dialog', { name: 'shell.composer.referChat' })
    const boxes = await within(dialog).findAllByRole('checkbox')
    expect(boxes).toHaveLength(2)
    expect(within(dialog).getByText('题库导入检查').closest('.tm-ref-row')).toHaveTextContent('shell.ref.messageCount 2')
    const apply = within(dialog).getByRole('button', { name: 'shell.ref.applyNone' })
    expect(apply).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(boxes[1])
    fireEvent.click(within(dialog).getByRole('button', { name: 'shell.ref.apply 1' }))
    expect(onApply).toHaveBeenCalledWith([{ sessionId: 'b', title: '题库导入检查' }])
    expect(onClose).toHaveBeenCalled()
  })

  it('history: the search field takes focus, and searching asks the server', async () => {
    const { HistoryReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    render(<HistoryReferencePanel open onClose={noop} onApply={noop} anchorRef={anchor} />)
    const field = await screen.findByRole('searchbox', { name: 'shell.ref.search' })
    expect(document.activeElement).toBe(field)
    fireEvent.change(field, { target: { value: '题库' } })
    await waitFor(() => expect(data.searchSessions).toHaveBeenCalledWith('题库', 50, 0, expect.anything()))
  })

  it('question bank: switching filters keeps the same list area and says when a filter is empty', async () => {
    const { QuestionBankReferencePanel } = await import('@/features/ui-layout/tm/reference/ReferencePanels')
    render(<QuestionBankReferencePanel open onClose={noop} onApply={noop} anchorRef={anchor} />)
    const dialog = await screen.findByRole('dialog', { name: 'shell.composer.referQuestionBank' })
    await within(dialog).findByText('求极限 lim (1−cos x)/x²')
    const list = dialog.querySelector('.tm-ref-list')
    fireEvent.click(within(dialog).getByRole('radio', { name: 'shell.ref.filterWrong' }))
    expect(await within(dialog).findByText('shell.ref.noWrong')).toBeInTheDocument()
    expect(dialog.querySelector('.tm-ref-list')).toBe(list)
    expect(within(dialog).getByRole('radio', { name: 'shell.ref.filterWrong' })).toHaveAttribute('aria-checked', 'true')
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
    vi.doUnmock('react-i18next')
    vi.resetModules()
    const { initI18n } = await import('@/i18n/init')
    initI18n('zh')
    const { LockedFeatureNotice } = await import('@/components/access/RequireCapability')
    render(<LockedFeatureNotice capability="llm" />)
    expect(screen.getByText('你的账户还没有分配对话模型，请联系管理员开通。')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/LLM/)
  })
})

describe('command palette', () => {
  it('leaves out the /space resource pages when the shell does not offer them', async () => {
    vi.doMock('@/features/capabilities/useCapabilityCatalog', () => ({ useCapabilityFilter: () => null }))
    vi.doMock('@/hooks/useLearningIndex', () => ({ useLearningIndex: () => ({ sources: {} }) }))
    vi.doMock('@/lib/learning-dashboard', () => ({ allLearningActivity: () => [] }))
    Element.prototype.scrollIntoView = () => {}
    const { CommandPalette } = await import('@/components/sidebar/CommandPalette')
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
    // The MCP page's row reads "MCP Services" / "MCP 服务" (whichever i18n is loaded).
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'mcp' } })
    expect(screen.getByText(/MCP/)).toBeInTheDocument()
    rerender(palette(false))
    expect(screen.queryByText(/MCP/)).toBeNull()
  })
})
