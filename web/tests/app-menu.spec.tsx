import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { AdminLink } from '@/components/auth/AdminLink'
import { LogoutButton } from '@/components/auth/LogoutButton'
import { ProfileLink } from '@/components/auth/ProfileLink'
import { AppMenu } from '@/components/sidebar/AppMenu'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { stubFetch, jsonResponse } from '@/tests/helpers/boundary'

initI18n('en')
vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
}))
beforeEach(() => invalidateAuthStatusCache())
afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
})

it.each([false, true])('keeps settings and real account links in the menu (compact: %s)', async compact => {
  vi.stubEnv('NEXT_PUBLIC_APP_VERSION', '9.8.7')
  stubFetch(request => request.pathname === '/api/auth/status'
    ? jsonResponse({ enabled: true, authenticated: true, username: 'learner', display_name: 'Learner', role: 'admin' })
    : undefined)
  const onNavigate = vi.fn()
  render(
    <AppMenu
      compact={compact}
      onNavigate={onNavigate}
      accountSlot={
        <>
          <ProfileLink menuItem />
          <AdminLink menuItem />
          <LogoutButton menuItem />
        </>
      }
    />,
  )
  const trigger = screen.getByRole('button', { name: 'Gradus' })
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  fireEvent.click(trigger)
  const menu = await screen.findByRole('menu', { name: 'Gradus' })
  expect(await within(menu).findByRole('menuitem', { name: /Learner/ })).toHaveAttribute('href', '/profile')
  expect(within(menu).getAllByRole('menuitem').map(item => item.textContent)).toEqual([
    'Settings', 'Learner', 'Admin', 'Sign out',
  ])
  expect(within(menu).getByRole('menuitem', { name: 'Settings' })).toHaveAttribute('href', '/settings')
  expect(within(menu).getByRole('menuitem', { name: /Learner/ })).toHaveAttribute('href', '/profile')
  expect(within(menu).getByRole('menuitem', { name: 'Admin' })).toHaveAttribute('href', '/admin/users')
  expect(within(menu).getByText('Web v9.8.7')).toHaveAttribute('title', 'Gradus Web v9.8.7')
  expect(within(menu).getByRole('menuitem', { name: 'Settings' })).toHaveFocus()
  // Focusing Profile starts the real Tooltip's lazy import. Keep its entire
  // resolution inside act before moving focus away and unmounting the menu.
  await act(async () => {
    fireEvent.keyDown(document, { key: 'ArrowDown' })
    await vi.dynamicImportSettled()
  })
  expect(within(menu).getByRole('menuitem', { name: /Learner/ })).toHaveFocus()
  expect(document.querySelector('[role="tooltip"][data-side]')).toHaveTextContent('My profile')
  fireEvent.keyDown(document, { key: 'ArrowDown' })
  expect(within(menu).getByRole('menuitem', { name: 'Admin' })).toHaveFocus()
  fireEvent.keyDown(document, { key: 'ArrowDown' })
  expect(within(menu).getByRole('menuitem', { name: 'Sign out' })).toHaveFocus()
  fireEvent.keyDown(document, { key: 'ArrowDown' })
  expect(within(menu).getByRole('menuitem', { name: 'Settings' })).toHaveFocus()
  fireEvent.keyDown(document, { key: 'ArrowUp' })
  expect(within(menu).getByRole('menuitem', { name: 'Sign out' })).toHaveFocus()
  fireEvent.keyDown(document, { key: 'Escape' })
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(trigger).toHaveFocus()
  expect(onNavigate).not.toHaveBeenCalled()
  fireEvent.click(trigger)
  fireEvent.click(screen.getByRole('menuitem', { name: 'Settings' }))
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(onNavigate).toHaveBeenCalledOnce()
})

it.each([false, true])('keeps native roles outside menus (collapsed: %s)', async collapsed => {
  stubFetch(request => request.pathname === '/api/auth/status'
    ? jsonResponse({ enabled: true, authenticated: true, username: 'learner', display_name: 'Learner', role: 'admin' })
    : undefined)
  render(<><ProfileLink collapsed={collapsed} /><AdminLink collapsed={collapsed} /><LogoutButton collapsed={collapsed} /></>)
  expect(await screen.findByRole('link', { name: collapsed ? 'My profile' : /Learner/ })).not.toHaveAttribute('role')
  expect(screen.getByRole('link', { name: 'Admin' })).not.toHaveAttribute('role')
  expect(screen.getByRole('button', { name: 'Sign out' })).not.toHaveAttribute('role')
})

it('offers settings without an account slot and dismisses on an outside click', () => {
  render(<AppMenu />)
  const trigger = screen.getByRole('button', { name: 'Gradus' })
  fireEvent.click(trigger)
  expect(screen.getAllByRole('menuitem')).toHaveLength(1)
  expect(screen.getByRole('menuitem', { name: 'Settings' })).toHaveAttribute('href', '/settings')
  fireEvent.pointerDown(document.body)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(trigger).toHaveAttribute('aria-expanded', 'false')
})
