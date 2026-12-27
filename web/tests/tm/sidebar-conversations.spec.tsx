// MIT-licensed project file (not derived from DeepTutor sources).
// Sidebar conversations interactions.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { chat, course, state } from '@/tests/helpers/tm-shell-state'
import { handlers, renderShell, setupShell } from '@/tests/helpers/tm-shell-render'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('next/navigation', async () => (await import('@/tests/helpers/tm-shell-state')).navigationMock)
vi.mock('next/dynamic', async () => (await import('@/tests/helpers/tm-shell-state')).dynamicMock)

describe('Gradus sidebar', () => {
  beforeEach(setupShell)
  afterEach(() => {
    vi.unstubAllGlobals()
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

    state.mapFails = false
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(screen.queryByText('Courses could not be loaded.')).toBeNull())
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
    const again = screen.getByRole('textbox', { name: 'Rename chat' })
    fireEvent.change(again, { target: { value: '不要的标题' } })
    fireEvent.keyDown(again, { key: 'Escape' })
    expect(handlers.onRenameSession).toHaveBeenCalledTimes(1)
  })
})
