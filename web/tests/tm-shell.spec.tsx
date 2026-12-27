// MIT-licensed project file (not derived from DeepTutor sources).
import { act, createEvent, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import type { CourseMap } from '@/lib/course-map-api'
import type { SessionSummary } from '@/lib/session-api'
import { buildConversationTree, dayBucket, latestOutlineSession } from '@/features/ui-layout/tm/conversation-tree'
import { AppShellTestProvider, jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')

const state = vi.hoisted(() => ({
  collapsed: false,
  mobile: false,
  admin: false,
  map: { courses: [], sessions: {} } as CourseMap,
  mapFails: false,
  pathname: '/chat',
  push: vi.fn(),
  setCollapsed: vi.fn(),
}))

const mediaListeners = new Set<() => void>()
Object.defineProperty(window, 'matchMedia', {
  configurable: true,
  value: (query: string) => ({
    get matches() {
      if (query.includes('max-width')) return state.mobile
      if (query.includes('min-width')) return !state.mobile
      return false
    },
    media: query,
    onchange: null,
    addListener: (fn: () => void) => mediaListeners.add(fn),
    removeListener: (fn: () => void) => mediaListeners.delete(fn),
    addEventListener: (_event: string, fn: () => void) => mediaListeners.add(fn),
    removeEventListener: (_event: string, fn: () => void) => mediaListeners.delete(fn),
    dispatchEvent: () => false,
  }),
})

function setMobileViewport(next: boolean) {
  state.mobile = next
  for (const listener of mediaListeners) listener()
}

vi.mock('next/navigation', () => ({
  usePathname: () => state.pathname,
  useRouter: () => ({ push: state.push, replace: vi.fn() }),
}))
vi.mock('next/dynamic', () => ({ default: () => () => null }))

const { TmSidebarShell } = await import('@/features/ui-layout/tm/TmSidebarShell')

const NOW = new Date(2026, 10, 15, 12, 0, 0)
const seconds = (date: Date) => date.getTime() / 1000

function chat(id: string, title: string, daysAgo: number, preferences: SessionSummary['preferences'] = {}): SessionSummary {
  const at = seconds(NOW) - daysAgo * 86_400
  return { id, session_id: id, title, created_at: at, updated_at: at, message_count: 2, last_message: '', preferences }
}

const course = (course_id: string, name: string, extra: Partial<CourseMap['courses'][number]> = {}) => ({
  course_id,
  name,
  discipline: 'math',
  path_id: `p_${course_id}`,
  path_status: 'final',
  status: 'active',
  updated_at: seconds(NOW) - 30 * 86_400,
  ...extra,
})

const filed = (course_id: string) => ({ course_id, path_id: `p_${course_id}`, folder_id: null })

describe('conversation tree', () => {
  const map: CourseMap = {
    courses: [course('c1', '高等数学'), course('c2', '生理学', { path_status: 'designing' }), course('c3', '旧课', { status: 'archived' })],
    sessions: { a: filed('c1'), b: filed('c1'), old: filed('c3'), pinnedInCourse: filed('c1') },
  }
  const sessions = [
    chat('a', '极限', 0),
    chat('b', '导数', 3),
    chat('old', '归档课程的对话', 0),
    chat('pinnedInCourse', '置顶的课程对话', 1, { pinned: true }),
    chat('loose', '随便问问', 0),
    chat('archived', '已归档', 0, { archived: true }),
    chat('thread', '旁支', 0, { parent_session_id: 'loose' }),
    chat('ancient', '很久以前', 90),
  ]

  it('files each conversation once: pinned, then its course, then by day', () => {
    const tree = buildConversationTree(sessions, map, NOW)
    expect(tree.pinned.map(s => s.session_id)).toEqual(['pinnedInCourse'])
    expect(tree.courses.map(f => [f.course.name, f.sessions.map(s => s.session_id), f.planning])).toEqual([
      ['高等数学', ['a', 'b'], false],
      ['生理学', [], true],
    ])
    expect(tree.recent.map(g => [g.bucket, g.sessions.map(s => s.session_id)])).toEqual([
      ['today', ['loose']],
      ['earlier', ['ancient']],
    ])
  })

  it('leaves out archived courses with their conversations and threads', () => {
    const ids = (() => {
      const tree = buildConversationTree(sessions, map, NOW)
      return [...tree.pinned, ...tree.courses.flatMap(f => f.sessions), ...tree.recent.flatMap(g => g.sessions)].map(s => s.session_id)
    })()
    for (const hidden of ['old', 'archived', 'thread']) expect(ids).not.toContain(hidden)
  })

  it('without a course map every conversation is listed by day', () => {
    const tree = buildConversationTree(sessions, { courses: [], sessions: {} }, NOW)
    expect(tree.courses).toEqual([])
    expect(tree.recentCount).toBe(5)
  })

  it('pages the loose conversations but counts them all', () => {
    const many = Array.from({ length: 7 }, (_, i) => chat(`s${i}`, `对话 ${i}`, i))
    const tree = buildConversationTree(many, { courses: [], sessions: {} }, NOW, 3)
    expect(tree.recent.flatMap(g => g.sessions)).toHaveLength(3)
    expect(tree.recentCount).toBe(7)
  })

  it('buckets by calendar day', () => {
    expect(dayBucket(seconds(new Date(2026, 10, 15, 0, 1)), NOW)).toBe('today')
    expect(dayBucket(seconds(new Date(2026, 10, 14, 23, 59)), NOW)).toBe('yesterday')
    expect(dayBucket(seconds(new Date(2026, 10, 10)), NOW)).toBe('week')
    expect(dayBucket(seconds(new Date(2026, 9, 20)), NOW)).toBe('month')
    expect(dayBucket(seconds(new Date(2026, 5, 1)), NOW)).toBe('earlier')
  })

  it('finds the most recent listed outline conversation for a planning course', () => {
    const planningCourse = course('c2', '生理学', { path_status: 'designing' })
    const c2Map: CourseMap = {
      courses: [planningCourse],
      sessions: { o1: filed('c2'), o3: filed('c2'), s1: filed('c2') },
    }
    const list = [
      chat('o1', '大纲一', 3, { workspace_mode: 'mastery_path', mastery_path_id: 'p_c2', mastery_session_mode: 'outline' }),
      chat('o2', '置顶大纲', 1, { pinned: true, workspace_mode: 'mastery_path', mastery_path_id: 'p_c2', mastery_session_mode: 'outline' }),
      chat('o3', '已归档大纲', 0, { archived: true, mastery_path_id: 'p_c2', mastery_session_mode: 'outline' }),
      chat('s1', '学习', 0, { workspace_mode: 'mastery_path', mastery_path_id: 'p_c2', mastery_session_mode: 'study' }),
    ]
    expect(latestOutlineSession(planningCourse, list, c2Map)?.session_id).toBe('o2')
    expect(latestOutlineSession(planningCourse, [list[2], list[3]], c2Map)).toBeNull()
  })
})

describe('Gradus sidebar', () => {
  const handlers = {
    onSelectSession: vi.fn(),
    onRenameSession: vi.fn(),
    onDeleteSession: vi.fn(),
    onOrganizeSession: vi.fn(),
    onNewChat: vi.fn(),
  }

  beforeEach(() => {
    invalidateAuthStatusCache()
    state.collapsed = false
    setMobileViewport(false)
    state.admin = false
    state.pathname = '/chat'
    state.mapFails = false
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1') } }
    state.push.mockReset()
    state.setCollapsed.mockReset()
    Object.values(handlers).forEach(fn => fn.mockReset())
    stubFetch(request => {
      if (request.pathname === '/api/auth/status') {
        return jsonResponse({
          enabled: true,
          authenticated: true,
          username: 'lin',
          user_id: 'u1',
          avatar: '',
          role: state.admin ? 'admin' : 'user',
        })
      }
      if (request.pathname === '/api/courses/session-map') {
        return state.mapFails ? jsonResponse({ detail: 'unavailable' }, 503) : jsonResponse(state.map)
      }
      return undefined
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function wrapShell(ui: React.ReactElement) {
    return (
      <AppShellTestProvider
        value={{
          sidebarCollapsed: state.collapsed,
          setSidebarCollapsed: state.setCollapsed,
        }}
      >
        {ui}
      </AppShellTestProvider>
    )
  }

  async function renderShell(
    sessions: SessionSummary[] = [chat('a', '极限', 0), chat('loose', '随便问问', 0)],
    extra: { activeSessionId?: string | null; loadingSessions?: boolean } = {},
  ) {
    const view = render(
      wrapShell(
        <TmSidebarShell
          showSessions
          sessions={sessions}
          activeSessionId={extra.activeSessionId ?? null}
          loadingSessions={extra.loadingSessions}
          {...handlers}
        />,
      ),
    )
    await screen.findByRole('button', { name: 'Account menu: lin' })
    await act(async () => {})
    return view
  }

  it('shows the fixed wordmark, the main places and the course tree', async () => {
    state.map = { ...state.map, courses: [...state.map.courses, course('c2', '生理学', { path_status: 'designing' })] }
    await renderShell()
    expect(screen.getByRole('img', { name: 'Gradus' })).toBeInTheDocument()
    const nav = screen.getByRole('navigation', { name: 'Main navigation' })
    expect(within(nav).getAllByRole('link').map(link => link.textContent)).toEqual([
      'New chat',
      'My learning',
      'Knowledge bases',
      'Personas',
    ])
    expect(within(nav).getByRole('button', { name: 'Search' })).toBeInTheDocument()
    // Hidden upstream places are not linked.
    expect(screen.queryByText(/partners|workspace/i)).not.toBeInTheDocument()

    const tree = screen.getByRole('tree', { name: 'Courses' })
    const toggle = within(tree).getByRole('treeitem', { name: '高等数学' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    // A course folder has its options (page, rename, archive); one being planned has none yet.
    fireEvent.click(screen.getByRole('button', { name: 'Course options: 高等数学' }))
    expect(screen.getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'Course details',
      'Rename',
      'Archive course',
    ])
    expect(screen.getByRole('menuitem', { name: 'Course details' })).toHaveAttribute('href', '/learning/courses/c1')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(within(tree).getByRole('treeitem', { name: '生理学' })).toBeInTheDocument()
    // A course still being planned keeps its "⋯" for archiving.
    expect(screen.getByRole('button', { name: 'Course options: 生理学' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: '极限' })).not.toBeInTheDocument()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('link', { name: '极限' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '随便问问' })).toBeInTheDocument()
  })

  it('opens the course of the conversation being read, and lets the learner fold it', async () => {
    await renderShell([chat('a', '极限', 0)], { activeSessionId: 'a' })
    expect(screen.getByRole('link', { name: '极限' })).toHaveAttribute('aria-current', 'page')
    const toggle = screen.getByRole('treeitem', { name: '高等数学' })
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('link', { name: '极限' })).not.toBeInTheDocument()
  })

  it('the course tree moves with the arrows, folds and opens', async () => {
    state.map = {
      courses: [course('c1', '高等数学'), course('c2', '生理学')],
      sessions: {},
    }
    await renderShell()
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    const second = within(tree).getByRole('treeitem', { name: '生理学' })
    expect(first).toHaveAttribute('tabindex', '0')
    expect(second).toHaveAttribute('tabindex', '-1')

    await act(async () => first.focus())
    fireEvent.keyDown(first, { key: 'ArrowDown' })
    expect(second).toHaveFocus()
    expect(second).toHaveAttribute('tabindex', '0')
    expect(first).toHaveAttribute('tabindex', '-1')

    fireEvent.keyDown(second, { key: 'ArrowRight' })
    expect(second).toHaveAttribute('aria-expanded', 'true')
    fireEvent.keyDown(second, { key: 'ArrowLeft' })
    expect(second).toHaveAttribute('aria-expanded', 'false')

    fireEvent.keyDown(second, { key: 'Enter' })
    expect(state.push).toHaveBeenCalledWith('/learning/courses/c2')
  })

  it('expanded course conversations are level-2 treeitems reached through the tree', async () => {
    state.map = {
      courses: [course('c1', '高等数学'), course('c2', '生理学')],
      sessions: { a: filed('c1'), b: filed('c1'), c: filed('c2') },
    }
    await renderShell([chat('a', '极限', 0), chat('b', '导数', 1), chat('c', '生理', 2)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    const second = within(tree).getByRole('treeitem', { name: '生理学' })
    await act(async () => first.focus())
    expect(first).toHaveAttribute('tabindex', '0')

    fireEvent.keyDown(first, { key: 'ArrowRight' })
    expect(first).toHaveAttribute('aria-expanded', 'true')
    expect(first).toHaveFocus()

    const a = within(tree).getByRole('treeitem', { name: '极限' })
    const b = within(tree).getByRole('treeitem', { name: '导数' })
    expect(a).toHaveAttribute('aria-level', '2')
    expect(a.closest('[role="group"]')).not.toBeNull()
    expect(a).not.toHaveAttribute('aria-expanded')

    fireEvent.keyDown(first, { key: 'ArrowRight' })
    expect(a).toHaveFocus()

    fireEvent.keyDown(a, { key: 'ArrowDown' })
    expect(b).toHaveFocus()
    expect(b).toHaveAttribute('tabindex', '0')
    expect(a).toHaveAttribute('tabindex', '-1')
    expect(tree.querySelectorAll('[tabindex="0"]')).toHaveLength(1)

    fireEvent.keyDown(b, { key: 'ArrowLeft' })
    expect(first).toHaveFocus()

    fireEvent.keyDown(first, { key: 'End' })
    expect(second).toHaveFocus()
    fireEvent.keyDown(second, { key: 'ArrowRight' })
    fireEvent.keyDown(second, { key: 'ArrowRight' })
    const c = within(tree).getByRole('treeitem', { name: '生理' })
    expect(c).toHaveFocus()

    fireEvent.keyDown(c, { key: 'Home' })
    expect(first).toHaveFocus()
    fireEvent.keyDown(first, { key: 'End' })
    expect(c).toHaveFocus()

    fireEvent.keyDown(c, { key: 'ArrowRight' })
    expect(c).toHaveFocus()
    fireEvent.keyDown(c, { key: 'Enter' })
    expect(handlers.onSelectSession).toHaveBeenCalledWith('c')
    fireEvent.keyDown(c, { key: ' ' })
    expect(handlers.onSelectSession).toHaveBeenCalledTimes(2)

    fireEvent.keyDown(c, { key: 'ArrowLeft' })
    expect(second).toHaveFocus()
    fireEvent.keyDown(second, { key: 'ArrowLeft' })
    expect(second).toHaveAttribute('aria-expanded', 'false')
    expect(second).toHaveFocus()
  })

  it('keeps the tree keys working from a conversation link, and the tab stop follows', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1'), b: filed('c1') } }
    await renderShell([chat('a', '极限', 0), chat('b', '导数', 1)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    fireEvent.click(within(tree).getByRole('treeitem', { name: '高等数学' }))
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    const a = within(tree).getByRole('treeitem', { name: '极限' })
    const b = within(tree).getByRole('treeitem', { name: '导数' })
    const link = within(a).getByRole('link', { name: '极限' })

    // Each treeitem is one tab stop; its row's "⋯" menu button is the only other.
    expect(link).toHaveAttribute('tabindex', '-1')
    expect(within(a).getByRole('button', { name: 'Chat options: 极限' }).tabIndex).toBe(0)

    // Clicking the title moves focus to the link, not to a second tab stop.
    await userEvent.setup().click(link)
    expect(link).toHaveFocus()
    expect(handlers.onSelectSession).toHaveBeenCalledWith('a')
    expect(a).toHaveAttribute('tabindex', '0')
    expect(b).toHaveAttribute('tabindex', '-1')

    fireEvent.keyDown(link, { key: 'ArrowDown' })
    expect(b).toHaveFocus()
    expect(b).toHaveAttribute('tabindex', '0')
    expect(a).toHaveAttribute('tabindex', '-1')

    fireEvent.keyDown(b, { key: 'ArrowUp' })
    expect(a).toHaveFocus()
    expect(a).toHaveAttribute('tabindex', '0')
    fireEvent.keyDown(a, { key: 'Home' })
    expect(first).toHaveFocus()
    fireEvent.keyDown(first, { key: 'End' })
    expect(b).toHaveFocus()
    expect(tree.querySelectorAll('[tabindex="0"]')).toHaveLength(1)
  })

  it('folds the course of the focused conversation and returns focus to the course', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1'), b: filed('c1') } }
    await renderShell([chat('a', '极限', 0), chat('b', '导数', 1)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    fireEvent.click(first)
    const b = within(tree).getByRole('treeitem', { name: '导数' })
    await act(async () => b.focus())
    expect(b).toHaveFocus()

    fireEvent.click(first)
    expect(first).toHaveAttribute('aria-expanded', 'false')
    expect(first).toHaveFocus()
    expect(first).toHaveAttribute('tabindex', '0')
    expect(screen.queryByRole('treeitem', { name: '导数' })).not.toBeInTheDocument()
  })

  it('hands the tab stop to the sibling above, then the course, when the active conversation leaves the list', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1'), b: filed('c1') } }
    const view = await renderShell([chat('a', '极限', 0), chat('b', '导数', 1)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    fireEvent.click(first)
    const b = within(tree).getByRole('treeitem', { name: '导数' })
    await act(async () => b.focus())
    expect(b).toHaveAttribute('tabindex', '0')

    // The conversation above it survives: the tab stop lands there.
    view.rerender(
      wrapShell(<TmSidebarShell showSessions sessions={[chat('a', '极限', 0)]} activeSessionId={null} {...handlers} />),
    )
    await act(async () => {})
    const a = within(tree).getByRole('treeitem', { name: '极限' })
    expect(a).toHaveAttribute('tabindex', '0')
    expect(a).toHaveFocus()

    // Then the course goes empty: the tab stop moves up to the course itself.
    view.rerender(wrapShell(<TmSidebarShell showSessions sessions={[]} activeSessionId={null} {...handlers} />))
    await act(async () => {})
    expect(first).toHaveAttribute('aria-expanded', 'true')
    expect(first).toHaveAttribute('tabindex', '0')
    expect(first).toHaveFocus()
  })

  it('expands an empty course without losing its keys', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: {} }
    await renderShell([])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    await act(async () => first.focus())

    fireEvent.keyDown(first, { key: 'ArrowRight' })
    expect(first).toHaveAttribute('aria-expanded', 'true')
    expect(within(tree).getByText('No chats yet')).toBeInTheDocument()
    // No child to enter, and nothing to fold: focus stays on the course.
    fireEvent.keyDown(first, { key: 'ArrowRight' })
    expect(first).toHaveFocus()

    fireEvent.keyDown(first, { key: 'Enter' })
    expect(state.push).toHaveBeenCalledWith('/learning/courses/c1')
  })

  it('folds a course still being planned with Enter instead of opening a page', async () => {
    state.map = { courses: [course('c1', '高等数学', { path_status: 'designing' })], sessions: {} }
    await renderShell([])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    await act(async () => first.focus())

    fireEvent.keyDown(first, { key: 'Enter' })
    expect(first).toHaveAttribute('aria-expanded', 'true')
    expect(state.push).not.toHaveBeenCalled()
    fireEvent.keyDown(first, { key: 'Enter' })
    expect(first).toHaveAttribute('aria-expanded', 'false')
    expect(state.push).not.toHaveBeenCalled()
  })

  it('starts a new conversation from the course row\'s "+", not by opening the course page', async () => {
    await renderShell([chat('a', '极限', 0)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    const start = within(tree).getByRole('button', { name: 'New conversation in “高等数学”' })
    expect(first).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(start)

    // The course page's "Start learning" pushes the same route for this path.
    expect(state.push).toHaveBeenCalledTimes(1)
    expect(state.push).toHaveBeenCalledWith('/chat?mode=learning&path=p_c1')
    expect(state.push).not.toHaveBeenCalledWith('/learning/courses/c1')
    // The click did not also reach the row: the course opened rather than folding again.
    expect(first).toHaveAttribute('aria-expanded', 'true')
    expect(within(tree).getByRole('link', { name: '极限' })).toBeInTheDocument()
  })

  it('the course "+" is a keyboard-reachable button the tree does not hijack', async () => {
    await renderShell()
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const start = within(tree).getByRole('button', { name: 'New conversation in “高等数学”' })

    await act(async () => start.focus())
    const enter = createEvent.keyDown(start, { key: 'Enter' })
    fireEvent(start, enter)
    expect(enter.defaultPrevented).toBe(false)
    expect(state.push).not.toHaveBeenCalledWith('/learning/courses/c1')

    await act(async () => start.focus())
    await userEvent.setup().keyboard('{Enter}')
    expect(state.push).toHaveBeenCalledWith('/chat?mode=learning&path=p_c1')
    expect(state.push).not.toHaveBeenCalledWith('/learning/courses/c1')
  })

  it('continues a course still being planned from its "+", in the course-creation outline hand-off', async () => {
    state.push.mockReset()
    sessionStorage.clear()
    state.map = { courses: [course('c2', '生理学', { path_status: 'designing' })], sessions: {} }
    await renderShell([])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '生理学' })
    const start = within(tree).getByRole('button', { name: 'New conversation in “生理学”' })
    expect(first).toHaveAttribute('aria-expanded', 'false')

    fireEvent.click(start)

    // The hand-off a newly created course opens with: the same path, in outline mode,
    // with its opening message queued for the conversation.
    expect(state.push).toHaveBeenCalledTimes(1)
    expect(state.push).toHaveBeenCalledWith('/chat?mode=learning&path=p_c2&kind=outline')
    expect(state.push).not.toHaveBeenCalledWith('/chat?mode=learning&path=p_c2')
    expect(state.push).not.toHaveBeenCalledWith('/learning/courses/c2')
    expect(sessionStorage.getItem('deeptutor.pendingPrompt.mastery_opening')).toBe(
      'Plan this course with me, and help me pick suitable materials.',
    )
    expect(first).toHaveAttribute('aria-expanded', 'true')
  })

  it('reuses the most recent outline conversation for a planning course "+" without queueing an opening prompt', async () => {
    state.push.mockReset()
    sessionStorage.clear()
    state.map = {
      courses: [course('c2', '生理学', { path_status: 'designing' })],
      sessions: { o1: filed('c2'), o2: filed('c2'), s1: filed('c2') },
    }
    const outlineOlder = chat('o1', '大纲一', 3, {
      workspace_mode: 'mastery_path',
      mastery_path_id: 'p_c2',
      mastery_session_mode: 'outline',
    })
    const outlineNewer = chat('o2', '大纲二', 1, {
      workspace_mode: 'mastery_path',
      mastery_path_id: 'p_c2',
      mastery_session_mode: 'outline',
    })
    const nonOutline = chat('s1', '学习', 0, {
      workspace_mode: 'mastery_path',
      mastery_path_id: 'p_c2',
      mastery_session_mode: 'study',
    })
    await renderShell([outlineOlder, nonOutline, outlineNewer])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const start = within(tree).getByRole('button', { name: 'New conversation in “生理学”' })

    fireEvent.click(start)

    expect(handlers.onSelectSession).toHaveBeenCalledTimes(1)
    expect(handlers.onSelectSession).toHaveBeenCalledWith('o2')
    expect(state.push).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('deeptutor.pendingPrompt.mastery_opening')).toBeNull()
  })

  it('lets a course still being planned be archived, without its page or rename', async () => {
    state.push.mockReset()
    state.map = { courses: [course('c2', '生理学', { path_status: 'designing' })], sessions: {} }
    await renderShell([])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '生理学' })

    fireEvent.click(within(tree).getByRole('button', { name: 'Course options: 生理学' }))

    expect(screen.getByRole('menuitem', { name: 'Archive course' })).toBeInTheDocument()
    expect(screen.queryByRole('menuitem', { name: 'Rename' })).toBeNull()
    expect(screen.queryByRole('menuitem', { name: 'Course details' })).toBeNull()
    expect(first).toHaveAttribute('aria-expanded', 'false')
    expect(state.push).not.toHaveBeenCalled()
  })

  it('takes the arrows the tree owns, even when they change nothing', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1') } }
    await renderShell([chat('a', '极限', 0)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const first = within(tree).getByRole('treeitem', { name: '高等数学' })
    fireEvent.click(first)
    const a = within(tree).getByRole('treeitem', { name: '极限' })

    // A conversation has no children: → belongs to the tree anyway.
    await act(async () => a.focus())
    const leaf = createEvent.keyDown(a, { key: 'ArrowRight' })
    fireEvent(a, leaf)
    expect(leaf.defaultPrevented).toBe(true)
    expect(a).toHaveFocus()

    // A folded course has nothing left to close: ← belongs to the tree anyway.
    fireEvent.keyDown(first, { key: 'ArrowLeft' })
    expect(first).toHaveAttribute('aria-expanded', 'false')
    expect(first).toHaveFocus()
    const folded = createEvent.keyDown(first, { key: 'ArrowLeft' })
    fireEvent(first, folded)
    expect(folded.defaultPrevented).toBe(true)
    expect(first).toHaveAttribute('aria-expanded', 'false')
    expect(first).toHaveFocus()
  })

  it('keeps the row menu button in the tree and leaves its popover and rename field their keys', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1'), b: filed('c1') } }
    await renderShell([chat('a', '极限', 0), chat('b', '导数', 1)])
    const tree = screen.getByRole('tree', { name: 'Courses' })
    fireEvent.click(within(tree).getByRole('treeitem', { name: '高等数学' }))
    const a = within(tree).getByRole('treeitem', { name: '极限' })
    const more = within(a).getByRole('button', { name: 'Chat options: 极限' })

    // The menu button stays Tab-reachable, and the tree's arrows still work from it.
    await act(async () => more.focus())
    expect(more.tabIndex).toBe(0)
    fireEvent.keyDown(more, { key: 'ArrowDown' })
    expect(within(tree).getByRole('treeitem', { name: '导数' })).toHaveFocus()
    expect(handlers.onSelectSession).not.toHaveBeenCalled()

    // Rename field: Space and ←/→ belong to the field, not to the tree.
    fireEvent.click(more)
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
    const input = screen.getByRole('textbox', { name: 'Rename chat' })
    await act(async () => input.focus())
    for (const key of [' ', 'ArrowLeft', 'ArrowRight']) {
      const event = createEvent.keyDown(input, { key })
      fireEvent(input, event)
      expect(event.defaultPrevented).toBe(false)
      expect(input).toHaveFocus()
    }
    expect(handlers.onSelectSession).not.toHaveBeenCalled()
    fireEvent.change(input, { target: { value: '新的标题' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(handlers.onRenameSession).toHaveBeenCalledWith('a', '新的标题')
    expect(handlers.onSelectSession).not.toHaveBeenCalled()
  })

  it('leaves pinned and recent conversations as plain links outside the tree', async () => {
    state.map = { courses: [], sessions: {} }
    await renderShell([chat('pinned', '置顶的', 1, { pinned: true }), chat('loose', '最近的', 0)])
    for (const name of ['置顶的', '最近的']) {
      const link = screen.getByRole('link', { name })
      const row = link.closest('li') as HTMLElement
      expect(row).not.toHaveAttribute('role')
      expect(row).not.toHaveAttribute('aria-level')
      expect(row).not.toHaveAttribute('tabindex')
      expect(link).not.toHaveAttribute('tabindex')
      expect(link.tabIndex).toBe(0)
    }
  })

  it('marks only the open conversation selected', async () => {
    state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1'), b: filed('c1') } }
    await renderShell([chat('a', '极限', 0), chat('b', '导数', 1)], { activeSessionId: 'a' })
    const tree = screen.getByRole('tree', { name: 'Courses' })
    const courseRow = within(tree).getByRole('treeitem', { name: '高等数学' })
    // The course of the open conversation opens; the tab stop is elsewhere.
    expect(courseRow).toHaveAttribute('tabindex', '0')
    expect(courseRow).not.toHaveAttribute('aria-selected')
    expect(within(tree).getByRole('treeitem', { name: '极限' })).toHaveAttribute('aria-selected', 'true')
    expect(within(tree).getByRole('treeitem', { name: '导数' })).toHaveAttribute('aria-selected', 'false')
  })

  it('says where conversations will appear when there are none', async () => {
    state.map = { courses: [], sessions: {} }
    await renderShell([])
    expect(screen.getByText('Chats you start appear here')).toBeInTheDocument()
  })

  it('keeps conversations listed and offers a retry when the course map fails', async () => {
    state.mapFails = true
    await renderShell()
    expect(screen.getByText('Courses could not be loaded.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '极限' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('shows a busy placeholder while conversations load', async () => {
    await renderShell([], { loadingSessions: true })
    expect(screen.getByLabelText('Loading chats')).toHaveAttribute('aria-busy', 'true')
  })

  it('opens the conversation "⋯" menu with its actions, even near the bottom of the viewport', async () => {
    await renderShell()
    const trigger = screen.getByRole('button', { name: 'Chat options: 随便问问' })
    const rectSpy = vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue({
      top: window.innerHeight - 40,
      bottom: window.innerHeight - 12,
      left: 220,
      right: 248,
      width: 28,
      height: 28,
      x: 220,
      y: window.innerHeight - 40,
      toJSON: () => ({}),
    })
    try {
      fireEvent.click(trigger)
      const menu = screen.getByRole('menu', { name: '随便问问' })
      expect(within(menu).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
        'Rename',
        'Pin',
        'Archive',
        'Delete',
      ])
      expect(menu.style.top).toBe('auto')
      expect(menu.style.bottom).toBe('44px')
    } finally {
      rectSpy.mockRestore()
    }
  })

  it('archives without asking and leaves delete to the caller', async () => {
    await renderShell()
    fireEvent.click(screen.getByRole('button', { name: 'Chat options: 随便问问' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Archive' }))
    expect(handlers.onOrganizeSession).toHaveBeenCalledWith('loose', { archived: true })
    fireEvent.click(screen.getByRole('button', { name: 'Chat options: 随便问问' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Delete' }))
    expect(handlers.onDeleteSession).toHaveBeenCalledWith('loose')
  })

  it('renames in place with Enter and cancels with Escape', async () => {
    await renderShell()
    fireEvent.click(screen.getByRole('button', { name: 'Chat options: 随便问问' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
    const input = screen.getByRole('textbox', { name: 'Rename chat' })
    fireEvent.change(input, { target: { value: '新的标题' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(handlers.onRenameSession).toHaveBeenCalledWith('loose', '新的标题')

    fireEvent.click(screen.getByRole('button', { name: 'Chat options: 随便问问' }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Rename' }))
    fireEvent.keyDown(screen.getByRole('textbox', { name: 'Rename chat' }), { key: 'Escape' })
    expect(handlers.onRenameSession).toHaveBeenCalledTimes(1)
  })

  it('collapsed on a wide screen becomes an icon rail, in the shell\'s order', async () => {
    state.collapsed = true
    await renderShell()
    const rail = screen.getByRole('complementary', { name: 'Sidebar' })
    expect(rail).toHaveClass('tm-rail')
    const controls = [
      ...rail.querySelectorAll<HTMLElement>('.tm-rail-top a, .tm-rail-top button, .tm-rail-nav a, .tm-rail-nav button'),
    ]
    expect(controls.map(node => node.getAttribute('aria-label'))).toEqual([
      'Expand sidebar',
      'New chat',
      'Search',
      'My learning',
      'Knowledge bases',
      'Personas',
    ])
    // Every icon names itself and carries a tooltip.
    for (const control of controls) expect(control).toHaveAttribute('aria-describedby')
    // The account stays at the foot.
    const foot = rail.querySelector('.tm-rail-foot')
    expect(foot).not.toBeNull()
    expect(within(foot as HTMLElement).getByRole('button', { name: 'Account menu: lin' })).toBeInTheDocument()
  })

  it('the rail marks the open page and expands back to the full sidebar', async () => {
    state.collapsed = true
    state.pathname = '/knowledge-bases'
    await renderShell()
    expect(screen.getByRole('link', { name: 'Knowledge bases' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: 'Personas' })).not.toHaveAttribute('aria-current')
    fireEvent.click(screen.getByRole('button', { name: 'Expand sidebar' }))
    expect(state.setCollapsed).toHaveBeenCalledWith(false)
  })

  it('the rail is reachable item by item from the keyboard', async () => {
    state.collapsed = true
    await renderShell()
    const rail = screen.getByRole('complementary', { name: 'Sidebar' })
    const controls = [
      ...rail.querySelectorAll<HTMLElement>('.tm-rail-top a, .tm-rail-top button, .tm-rail-nav a, .tm-rail-nav button'),
    ]
    const user = userEvent.setup()
    for (const control of controls) {
      await user.tab()
      expect(document.activeElement).toBe(control)
    }
  })

  it('in the drawer offers close instead of collapse', async () => {
    setMobileViewport(true)
    state.collapsed = true
    await renderShell()
    expect(screen.getByRole('button', { name: 'Close sidebar' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Skip to main content' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Collapse sidebar' })).not.toBeInTheDocument()
  })

  it('collapsing the sidebar dismisses the toggle hint at the press', async () => {
    await renderShell()
    const trigger = screen.getByRole('button', { name: 'Collapse sidebar' })
    const wrapper = trigger.parentElement!
    fireEvent.pointerEnter(wrapper, {
      pointerType: 'mouse',
      clientX: 10,
      clientY: 10,
    })
    await waitFor(() => {
      const hint = document.body.querySelector('[role="tooltip"].fixed')
      expect(hint).toHaveTextContent('Collapse sidebar')
    })

    fireEvent.pointerDown(trigger, { pointerType: 'mouse' })
    fireEvent.pointerUp(trigger, { pointerType: 'mouse' })
    fireEvent.click(trigger)

    expect(state.setCollapsed).toHaveBeenCalledWith(true)
    expect(document.body.querySelector('[role="tooltip"].fixed')).toBeNull()
  })

  it('expanding the sidebar dismisses the rail hint at the press', async () => {
    state.collapsed = true
    await renderShell()
    const trigger = screen.getByRole('button', { name: 'Expand sidebar' })
    const wrapper = trigger.parentElement!
    fireEvent.pointerEnter(wrapper, {
      pointerType: 'mouse',
      clientX: 10,
      clientY: 10,
    })
    await waitFor(() => {
      const hint = document.body.querySelector('[role="tooltip"].fixed')
      expect(hint).toHaveTextContent('Expand sidebar')
    })

    fireEvent.pointerDown(trigger, { pointerType: 'mouse' })
    fireEvent.pointerUp(trigger, { pointerType: 'mouse' })
    fireEvent.click(trigger)

    expect(state.setCollapsed).toHaveBeenCalledWith(false)
    expect(document.body.querySelector('[role="tooltip"].fixed')).toBeNull()
  })

  it('the account menu holds the account places and More', async () => {
    state.admin = true
    const { container } = await renderShell()
    // The gear is gone; the account menu is the single entry point.
    expect(container.querySelector('.tm-account-settings')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Account menu: lin' }))
    const menu = screen.getByRole('menu', { name: 'Account' })
    expect(within(menu).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'Profile',
      'Settings',
      'Archived',
      'Admin panel',
      'More',
      'Sign out',
    ])
    expect(within(menu).getByRole('menuitem', { name: 'Settings' })).toHaveAttribute('href', '/settings')
    expect(within(menu).getByRole('menuitem', { name: 'Admin panel' })).toHaveAttribute('href', '/admin')
    fireEvent.click(within(menu).getByRole('menuitem', { name: 'More' }))
    const more = screen.getByRole('menu', { name: 'More' })
    expect(within(more).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'Back',
      'Calendar',
      'Task board',
      'Notes',
    ])
  })

  it('an ordinary account sees its navigation destinations', async () => {
    await renderShell()
    const nav = screen.getByRole('navigation', { name: 'Main navigation' })
    expect(within(nav).getByRole('link', { name: 'Knowledge bases' })).toBeInTheDocument()
    expect(within(nav).getByRole('link', { name: 'Personas' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Account menu: lin' }))
    expect(screen.queryByRole('menuitem', { name: 'Admin panel' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('menuitem', { name: 'More' }))
    expect(within(screen.getByRole('menu', { name: 'More' })).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
      'Back',
      'Calendar',
      'Task board',
      'Notes',
    ])
  })
})
