// Modified by the Gradus project, 2026.
import { act, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LayoutSidebarShell } from '@/features/ui-layout/slots'
import { useCapabilityLabel, useUiLayoutLabel } from '@/features/ui-layout/tokens'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { writeStoredUiLayout } from '@/lib/ui-layout'
import { AppShellTestProvider, jsonResponse, stubFetch } from '@/tests/helpers/boundary'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }))
vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}))

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-ui-layout')
  invalidateAuthStatusCache()
  // The real sidebars read who is signed in and which modules are installed.
  stubFetch(request => {
    if (request.pathname === '/api/auth/status') return jsonResponse({ enabled: false, authenticated: false })
    if (request.pathname === '/api/modules') return jsonResponse({ modules: [] })
    return undefined
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function Labels() {
  const space = useUiLayoutLabel('space')
  const capabilityLabel = useCapabilityLabel()
  return (
    <p>
      {[space, capabilityLabel({ value: '', label: 'Chat' }), capabilityLabel({ value: 'deep_research', label: 'Deep Research' })].join(' / ')}
    </p>
  )
}

// What tells the three real sidebars apart on screen.
const gradusNavigation = () => screen.queryByRole('navigation', { name: 'shell.mainNavigation' })
const modernSearch = () => screen.queryByRole('button', { name: 'navigation.search' })
const classicHome = () => screen.queryByRole('link', { name: 'Home' })

it('renders the Gradus UI by default and switches slots and tokens together', async () => {
  render(
    <AppShellTestProvider>
      <LayoutSidebarShell />
      <Labels />
    </AppShellTestProvider>,
  )
  expect(gradusNavigation()).toBeInTheDocument()
  expect(modernSearch()).not.toBeInTheDocument()
  expect(classicHome()).not.toBeInTheDocument()
  expect(screen.getByText('navigation.resources / Auto / Deep Research')).toBeInTheDocument()

  act(() => writeStoredUiLayout('modern'))
  // The other layouts' shells load on demand.
  expect(await screen.findByRole('button', { name: 'navigation.search' })).toBeInTheDocument()
  expect(gradusNavigation()).not.toBeInTheDocument()
  expect(document.documentElement).toHaveAttribute('data-ui-layout', 'modern')

  act(() => writeStoredUiLayout('classic'))

  expect(await screen.findByRole('link', { name: 'Home' })).toBeInTheDocument()
  expect(modernSearch()).not.toBeInTheDocument()
  expect(gradusNavigation()).not.toBeInTheDocument()
  expect(screen.getByText('Learning Space / Chat / Deep Research')).toBeInTheDocument()
  expect(document.documentElement).toHaveAttribute('data-ui-layout', 'classic')
})
