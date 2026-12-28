// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import AppShell, { useSidebarDrawer } from '@/components/layout/AppShell'
import { installViewport } from './helpers/viewport'

vi.mock('next/navigation', () => ({ usePathname: () => '/chat' }))
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }))
// A phone-width screen, read through the real useDevice.
installViewport(() => true)

function Drawer() {
  const drawer = useSidebarDrawer()
  return (
    <aside>
      <button type="button" onClick={() => drawer?.close()}>
        close drawer
      </button>
      <a href="/learning">my learning</a>
    </aside>
  )
}

function renderShell() {
  render(
    <AppShell sidebar={<Drawer />}>
      <button type="button">page action</button>
    </AppShell>,
  )
  return screen.getByRole('button', { name: 'Open navigation' })
}

it('moves focus into the open drawer, keeps it there and gives it back on Escape', async () => {
  const toggle = renderShell()
  toggle.focus()
  await act(async () => fireEvent.click(toggle))

  const close = screen.getByRole('button', { name: 'close drawer' })
  const last = screen.getByRole('link', { name: 'my learning' })
  expect(close).toHaveFocus()
  // The page behind cannot be reached while the drawer is open.
  expect(document.querySelector('main')).toHaveAttribute('inert')

  // Tab cycles inside the drawer in both directions.
  last.focus()
  fireEvent.keyDown(window, { key: 'Tab' })
  expect(close).toHaveFocus()
  fireEvent.keyDown(window, { key: 'Tab', shiftKey: true })
  expect(last).toHaveFocus()

  await act(async () => fireEvent.keyDown(window, { key: 'Escape' }))
  expect(toggle).toHaveFocus()
  expect(document.querySelector('main')).not.toHaveAttribute('inert')
})

it('gives focus back to the toggle when the drawer closes itself', async () => {
  const toggle = renderShell()
  await act(async () => fireEvent.click(toggle))
  await act(async () => fireEvent.click(screen.getByRole('button', { name: 'close drawer' })))
  expect(toggle).toHaveFocus()
})

it('leads with a skip link that moves focus to the page', () => {
  renderShell()
  const skip = screen.getByRole('link', { name: 'shell.skipToContent' })
  expect(skip).toHaveClass('dt-skip-link')
  expect(skip).toBe(document.querySelector('a.dt-skip-link'))
  fireEvent.click(skip)
  expect(document.querySelector('main')).toHaveFocus()
})
