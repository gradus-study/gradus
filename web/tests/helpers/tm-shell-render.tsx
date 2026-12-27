// MIT-licensed project file (not derived from DeepTutor sources).
// Shared sidebar rendering and boundary setup.
import { act, render, screen } from '@testing-library/react'
import { vi } from 'vitest'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import type { SessionSummary } from '@/lib/session-api'
import { AppShellTestProvider, jsonResponse, stubFetch } from '@/tests/helpers/boundary'
import { chat, course, filed, setMobileViewport, state } from './tm-shell-state'

initI18n('en')
export const { TmSidebarShell } = await import('@/features/ui-layout/tm/TmSidebarShell')

export const handlers = {
  onSelectSession: vi.fn(),
  onRenameSession: vi.fn(),
  onDeleteSession: vi.fn(),
  onOrganizeSession: vi.fn(),
  onNewChat: vi.fn(),
}

export function setupShell() {
  invalidateAuthStatusCache()
  state.collapsed = false
  setMobileViewport(false)
  state.admin = false
  state.pathname = '/chat'
  state.mapFails = false
  state.map = { courses: [course('c1', '高等数学')], sessions: { a: filed('c1') } }
  state.push.mockReset()
  state.setCollapsed.mockReset()
  Object.values(handlers).forEach(fn => fn.mockReset())
  stubFetch(request => {
    if (request.pathname === '/api/auth/status') {
      return jsonResponse({
        enabled: true,
        authenticated: true,
        username: 'lin',
        user_id: 'u1',
        avatar: '',
        role: state.admin ? 'admin' : 'user',
      })
    }
    if (request.pathname === '/api/courses/session-map') {
      return state.mapFails ? jsonResponse({ detail: 'unavailable' }, 503) : jsonResponse(state.map)
    }
    return undefined
  })
}

export function wrapShell(ui: React.ReactElement) {
  return (
    <AppShellTestProvider
      value={{
        sidebarCollapsed: state.collapsed,
        setSidebarCollapsed: state.setCollapsed,
      }}
    >
      {ui}
    </AppShellTestProvider>
  )
}

export async function renderShell(
  sessions: SessionSummary[] = [chat('a', '极限', 0), chat('loose', '随便问问', 0)],
  extra: { activeSessionId?: string | null; loadingSessions?: boolean } = {},
) {
  const view = render(
    wrapShell(
      <TmSidebarShell
        showSessions
        sessions={sessions}
        activeSessionId={extra.activeSessionId ?? null}
        loadingSessions={extra.loadingSessions}
        {...handlers}
      />,
    ),
  )
  await screen.findByRole('button', { name: 'Account menu: lin' })
  await act(async () => {})
  return view
}
