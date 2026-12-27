// Modified by the Gradus project, 2026.
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { MessageSquare, Microscope } from 'lucide-react'
import { initI18n } from '@/i18n/init'
import PageCustomizeDialog from '@/components/customization/PageCustomizeDialog'
import { PageCustomizationProvider } from '@/context/PageCustomizationContext'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { DEFAULT_PAGE_CUSTOMIZATION, type PageCustomization } from '@/lib/page-customization'
import NewLearningPage from '@/components/learning/NewLearningPage'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')

const nav = vi.hoisted(() => ({ push: vi.fn() }))

vi.mock('next/navigation', () => ({
  usePathname: () => '/learning/new',
  useRouter: () => ({ push: nav.push }),
  useSearchParams: () => new URLSearchParams(),
}))

const capabilities = [
  { value: '', label: 'Chat', description: 'Chat', icon: MessageSquare, allowedTools: [] },
  {
    value: 'deep_research',
    label: 'Research',
    description: 'Research',
    icon: Microscope,
    allowedTools: [],
  },
]

let serverValue: PageCustomization
let failSave: boolean
let fetchControl: ReturnType<typeof stubFetch>

beforeEach(() => {
  nav.push.mockReset()
  invalidateAuthStatusCache()
  window.history.replaceState({}, '', '/learning/new?dt_workspace=workspace-a')
  serverValue = structuredClone(DEFAULT_PAGE_CUSTOMIZATION)
  failSave = false
  fetchControl = stubFetch(request => {
    if (request.pathname === '/api/settings/page-customization' && request.method === 'GET') {
      return jsonResponse(serverValue)
    }
    if (request.pathname.startsWith('/api/settings/page-customization/') && request.method === 'PUT') {
      if (failSave) {
        return jsonResponse({ detail: 'offline' }, 500)
      }
      const section = request.pathname.split('/').pop() as keyof PageCustomization
      serverValue = { ...serverValue, [section]: request.json() } as PageCustomization
      return jsonResponse(serverValue)
    }
    if (request.pathname === '/api/modules' && request.method === 'GET') {
      return jsonResponse({
        modules: [
          {
            id: 'books',
            installed: true,
            enabled: false,
            ready: false,
            navigation: ['/learning/books'],
            issues: [],
          },
        ],
      })
    }
    if (request.pathname === '/api/auth/status') {
      return jsonResponse({ enabled: false, authenticated: false })
    }
    return undefined
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
})

async function dialog(close = vi.fn()) {
  const view = render(
    <PageCustomizationProvider>
      <PageCustomizeDialog
        page="chat"
        initial={serverValue}
        capabilities={capabilities}
        onClose={close}
      />
    </PageCustomizationProvider>
  )
  await screen.findByRole('button', { name: 'Input tools' })
  return view
}

it('saves selected controls and modes without changing core chat', async () => {
  const close = vi.fn()
  await dialog(close)
  expect(screen.queryByRole('switch', { name: /^Chat/ })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('switch', { name: /Research/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Input tools' }))
  fireEvent.click(screen.getByRole('switch', { name: 'Voice input' }))
  fireEvent.click(screen.getByRole('switch', { name: 'MCP connectors' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(close).toHaveBeenCalled())
  const puts = fetchControl.calls.filter(
    c => c.pathname === '/api/settings/page-customization/chat' && c.method === 'PUT'
  )
  expect(puts).toHaveLength(1)
  expect(puts[0].json()).toEqual(
    expect.objectContaining({
      hidden_modes: ['deep_research'],
      controls: expect.objectContaining({ voice: false, mcp: false, skills: true }),
    })
  )
})

it('keeps the draft on save failure and does not save on cancel', async () => {
  const close = vi.fn()
  failSave = true
  await dialog(close)
  fireEvent.click(screen.getByRole('button', { name: 'Input tools' }))
  fireEvent.click(screen.getByRole('switch', { name: 'Voice input' }))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await screen.findByRole('alert')
  expect(screen.getByRole('switch', { name: 'Voice input' })).not.toBeChecked()
  expect(close).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  expect(close).toHaveBeenCalledOnce()
  expect(
    fetchControl.calls.filter(
      c => c.pathname === '/api/settings/page-customization/chat' && c.method === 'PUT'
    )
  ).toHaveLength(1)
})

it('shows only selected learning methods that modules and account policy allow', async () => {
  serverValue.learning.hidden_features = ['mastery']
  render(
    <PageCustomizationProvider>
      <NewLearningPage />
    </PageCustomizationProvider>
  )
  const practiceButton = await screen.findByRole('button', { name: /^Practice/ })
  expect(screen.queryByRole('button', { name: /Course/ })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /^Books/ })).not.toBeInTheDocument()
  fireEvent.click(practiceButton)
  expect(nav.push).toHaveBeenCalledWith('/learning/practice?create=1&dt_workspace=workspace-a')
})

it('offers a new learning conversation card that opens the chat page in learning mode', async () => {
  render(
    <PageCustomizationProvider>
      <NewLearningPage />
    </PageCustomizationProvider>
  )
  const card = await screen.findByRole('button', { name: /^New learning conversation/ })
  fireEvent.click(card)
  expect(nav.push).toHaveBeenCalledWith('/chat?mode=learning&dt_workspace=workspace-a')
})

it('leaves a way to restore choices when every learning method is hidden', async () => {
  serverValue.learning.hidden_features = ['books', 'mastery', 'practice']
  render(
    <PageCustomizationProvider>
      <NewLearningPage />
    </PageCustomizationProvider>
  )
  expect(await screen.findByText('Make room for your next learning goal')).toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: 'Customize page' })).toHaveLength(2)
})
