// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import UtilitySidebar from '@/components/sidebar/UtilitySidebar'
import WorkspaceSidebar from '@/components/sidebar/WorkspaceSidebar'
import { ChatStateAdapterProvider } from '@/features/chat/ChatStateAdapter'
import { invalidateClientCache } from '@/core/client-cache'
import { initI18n } from '@/i18n/init'
import { AppShellTestProvider, jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')
vi.mock('next/navigation', () => ({
  usePathname: () => '/chat',
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push: vi.fn() }),
}))
vi.mock('next/image', () => ({ default: () => null }))

beforeEach(() => {
  invalidateClientCache('')
  localStorage.setItem('gradus.ui-layout', 'classic')
  window.history.replaceState({}, '', '/chat')
})
afterEach(() => vi.unstubAllGlobals())

it.each([
  ['UtilitySidebar', UtilitySidebar],
  ['WorkspaceSidebar', WorkspaceSidebar],
] as const)('%s pins and deletes a conversation in the default scope', async (_name, Sidebar) => {
  let session = {
    id: 'retained',
    session_id: 'retained',
    title: 'Retained conversation',
    created_at: 1,
    updated_at: 1,
    message_count: 1,
    last_message: 'Hello',
    content_workspace_id: '',
    preferences: { pinned: false },
  }
  const otherSession = {
    ...session,
    id: 'other',
    session_id: 'other',
    title: 'Other conversation',
  }
  let deleted = false
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  const { calls } = stubFetch(request => {
    if (request.pathname === '/api/sessions')
      return jsonResponse({ sessions: deleted ? [otherSession] : [session, otherSession] })
    if (request.pathname === '/api/sessions/retained/organization' && request.method === 'PATCH') {
      expect(request.json()).toEqual({ pinned: true })
      session = { ...session, updated_at: 2, preferences: { pinned: true } }
      return jsonResponse({ session })
    }
    if (request.pathname === '/api/sessions/retained' && request.method === 'DELETE') {
      deleted = true
      return jsonResponse({ deleted: true })
    }
    if (request.pathname === '/api/mastery-paths/topics/index') return jsonResponse({ topics: [] })
    if (request.pathname === '/api/auth/status')
      return jsonResponse({ enabled: false, authenticated: false })
    if (request.pathname === '/api/modules') return jsonResponse({ modules: [] })
    return undefined
  })
  render(
    <AppShellTestProvider>
      <ChatStateAdapterProvider>
        <Sidebar />
      </ChatStateAdapterProvider>
    </AppShellTestProvider>
  )
  expect(await screen.findByText('Retained conversation')).toBeVisible()
  const openActions = () =>
    fireEvent.click(
      within(screen.getByRole('button', { name: /Retained conversation/ })).getByRole('button', {
        name: 'Conversation actions',
      })
    )
  openActions()
  fireEvent.click(screen.getByRole('menuitem', { name: 'Pin' }))
  await waitFor(() => expect(session.preferences.pinned).toBe(true))
  openActions()
  expect(await screen.findByRole('menuitem', { name: 'Unpin' })).toBeVisible()
  fireEvent.click(screen.getByRole('menuitem', { name: 'Delete chat' }))
  await waitFor(() => expect(screen.queryByText('Retained conversation')).not.toBeInTheDocument())
  expect(deleted).toBe(true)
  expect(screen.getByText('Other conversation')).toBeVisible()
  const mutations = calls.filter(call => ['PATCH', 'DELETE'].includes(call.method))
  expect(mutations.map(call => [call.method, call.pathname])).toEqual([
    ['PATCH', '/api/sessions/retained/organization'],
    ['DELETE', '/api/sessions/retained'],
  ])
  for (const call of mutations) {
    expect(call.searchParams.toString()).toBe('')
    expect(call.headers.has('X-DeepTutor-Workspace')).toBe(false)
  }
})
