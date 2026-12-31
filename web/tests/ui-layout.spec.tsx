// Modified by the Gradus project, 2026.
import { isValidElement } from 'react'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LayoutSidebarShell } from '@/features/ui-layout/slots'
import { ClassicSidebarShell } from '@/features/ui-layout/classic/ClassicSidebarShell'
import { SidebarShell } from '@/components/sidebar/SidebarShell'
import AppShell from '@/components/layout/AppShell'
import UtilityLayout from '@/app/(utility)/layout'
import RootLayout from '@/app/layout'
import { LegacyScopeCanonicalizer } from '@/components/layout/LegacyScopeCanonicalizer'
import { useCapabilityLabel, useUiLayoutLabel } from '@/features/ui-layout/tokens'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { writeStoredUiLayout } from '@/lib/ui-layout'
import { AppShellTestProvider, jsonResponse, stubFetch } from '@/tests/helpers/boundary'

vi.mock('react-i18next', async importOriginal => ({
  ...await importOriginal<typeof import('react-i18next')>(),
  useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }),
}))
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
    if (request.pathname === '/api/settings') return jsonResponse({ catalog: {} })
    if (request.pathname === '/api/sessions') return jsonResponse({ sessions: [], total: 0 })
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

it('keeps the brand entry visible in collapsed modern and classic sidebars', async () => {
  let view!: ReturnType<typeof render>
  await act(async () => {
    view = render(
      <AppShellTestProvider value={{ sidebarCollapsed: true }}>
        <SidebarShell />
      </AppShellTestProvider>,
    )
  })
  expect(screen.getByRole('button', { name: 'Gradus' })).toHaveAttribute('aria-haspopup', 'menu')

  await act(async () => {
    view.rerender(
      <AppShellTestProvider value={{ sidebarCollapsed: true }}>
        <ClassicSidebarShell />
      </AppShellTestProvider>,
    )
  })
  expect(screen.getByRole('link', { name: 'Gradus' })).toHaveAttribute('href', '/')
  expect(screen.getByRole('img', { name: 'Gradus' })).toHaveAttribute('src', '/brand/icon.svg')
})

it.each([false, true])('closes the shell drawer when settings is chosen from the modern app menu (collapsed: %s)', async collapsed => {
  render(
    <AppShellTestProvider value={{ sidebarCollapsed: collapsed }}>
      <AppShell sidebar={<SidebarShell />}><p>Current page</p></AppShell>
    </AppShellTestProvider>,
  )
  const navigation = screen.getByRole('button', { name: 'Open navigation' })
  await act(async () => {
    fireEvent.click(navigation)
    await vi.dynamicImportSettled()
  })
  expect(navigation).toHaveAttribute('aria-expanded', 'true')
  fireEvent.click(screen.getByRole('button', { name: 'Gradus' }))
  const settings = within(screen.getByRole('menu', { name: 'Gradus' })).getByRole('menuitem', { name: 'Settings' })
  expect(settings).toHaveAttribute('href', '/settings')
  fireEvent.click(settings)
  expect(screen.queryByRole('menu')).not.toBeInTheDocument()
  expect(navigation).toHaveAttribute('aria-expanded', 'false')
  expect(screen.getByText('Current page')).toBeInTheDocument()
})

it('renders utility content inside the real gated shell with navigation available', async () => {
  writeStoredUiLayout('modern')
  await act(async () => {
    render(
      <AppShellTestProvider>
        <UtilityLayout><h1>Utility page content</h1></UtilityLayout>
      </AppShellTestProvider>,
    )
  })
  expect(await screen.findByRole('heading', { name: 'Utility page content' })).toBeInTheDocument()
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Gradus' }))
  })
  expect(within(screen.getByRole('menu')).getByRole('menuitem', { name: 'Settings' })).toHaveAttribute('href', '/settings')
})

it('mounts the URL canonicalizer in the root route tree', () => {
  const root = RootLayout({ children: <p>Root route</p> })
  const elements: React.ReactElement[] = []
  const visit = (value: unknown) => {
    if (Array.isArray(value)) {
      value.forEach(visit)
    } else if (isValidElement(value)) {
      elements.push(value)
      visit(value.props.children)
    }
  }
  visit(root)
  expect(elements.some(element => element.type === LegacyScopeCanonicalizer)).toBe(true)
})
