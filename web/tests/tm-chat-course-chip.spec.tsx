// MIT-licensed project file (not derived from DeepTutor sources).
/** Course choices and the course chip in chat conversations. */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'
import { COURSE_SESSION_CHANGED_EVENT, type CourseSessionView } from '@/lib/course-api'
import { CourseChip } from '@/features/ui-layout/tm/course/CourseChip'
import { chipCourse, courseChoices, useLeaveCourse } from '@/features/ui-layout/tm/course/course-choices'
import {
  cleanupTmChatPage,
  course,
  courseListCalls,
  courseSessionGetCalls,
  noop,
  putBindingCalls,
  resetTmChatPage,
  state,
  unbindCalls,
  view,
} from '@/tests/helpers/tm-chat-page-support'
import { jsonResponse } from '@/tests/helpers/boundary'

vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: state.push, replace: state.replace }),
}))

beforeEach(resetTmChatPage)
afterEach(cleanupTmChatPage)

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

  it.each([
    [null, 'Choose course', 'Choose course'],
    ['s1', 'Course: 高等数学', '高等数学'],
  ])('at sm and above keeps the text chip without a tooltip for %s', async (sessionId, accessibleName, text) => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    twoCourses()

    render(<CourseChip sessionId={sessionId} />)

    const picker = await screen.findByRole('button', { name: accessibleName })
    expect(picker).toHaveTextContent(text)
    await act(async () => picker.focus())
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  })

  it('below sm renders the unfiled picker as an icon with an accessible name and tooltip', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      matches: query === '(max-width: 639.98px)',
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    twoCourses()

    render(<CourseChip sessionId={null} />)

    const picker = await screen.findByRole('button', { name: 'Choose course' })
    expect(picker).not.toHaveTextContent('Choose course')
    act(() => picker.focus())
    expect(await screen.findByRole('tooltip', { name: 'Choose course' })).toBeInTheDocument()
  })

  it('below sm renders a selected picker as an icon with the course accessible name and tooltip', async () => {
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      matches: query === '(max-width: 639.98px)',
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    twoCourses()

    render(<CourseChip sessionId="s1" />)

    const picker = await screen.findByRole('button', { name: 'Course: 高等数学' })
    expect(picker).not.toHaveTextContent('高等数学')
    act(() => picker.focus())
    expect(await screen.findByRole('tooltip', { name: 'Course: 高等数学' })).toBeInTheDocument()
  })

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
