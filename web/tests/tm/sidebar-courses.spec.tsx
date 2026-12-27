// MIT-licensed project file (not derived from DeepTutor sources).
// Sidebar courses interactions.
import { act, createEvent, fireEvent, screen, within } from '@testing-library/react'
import { chat, course, filed, state } from '@/tests/helpers/tm-shell-state'
import { handlers, renderShell, setupShell } from '@/tests/helpers/tm-shell-render'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('next/navigation', async () => (await import('@/tests/helpers/tm-shell-state')).navigationMock)
vi.mock('next/dynamic', async () => (await import('@/tests/helpers/tm-shell-state')).dynamicMock)

describe('Gradus sidebar', () => {
  beforeEach(setupShell)
  afterEach(() => {
    vi.unstubAllGlobals()
  })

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
})
