// MIT-licensed project file (not derived from DeepTutor sources).
// Sidebar keyboard interactions.
import { act, createEvent, fireEvent, screen, within } from '@testing-library/react'
import { chat, course, filed, state } from '@/tests/helpers/tm-shell-state'
import { handlers, renderShell, wrapShell, TmSidebarShell, setupShell } from '@/tests/helpers/tm-shell-render'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('next/navigation', async () => (await import('@/tests/helpers/tm-shell-state')).navigationMock)
vi.mock('next/dynamic', async () => (await import('@/tests/helpers/tm-shell-state')).dynamicMock)

describe('Gradus sidebar', () => {
  beforeEach(setupShell)
  afterEach(() => {
    vi.unstubAllGlobals()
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
})
