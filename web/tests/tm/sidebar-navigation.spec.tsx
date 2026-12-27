// MIT-licensed project file (not derived from DeepTutor sources).
// Sidebar navigation interactions.
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { chat, setMobileViewport, state } from '@/tests/helpers/tm-shell-state'
import { renderShell, setupShell } from '@/tests/helpers/tm-shell-render'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('next/navigation', async () => (await import('@/tests/helpers/tm-shell-state')).navigationMock)
vi.mock('next/dynamic', async () => (await import('@/tests/helpers/tm-shell-state')).dynamicMock)

describe('Gradus sidebar', () => {
  beforeEach(setupShell)
  afterEach(() => {
    vi.unstubAllGlobals()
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
