import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { AppShellProvider } from '@/context/AppShellContext'
import { ChatStateAdapterProvider } from '@/features/chat/ChatStateAdapter'
import ChatWorkspace from '@/features/chat/components/ChatWorkspace'
import { initI18n } from '@/i18n/init'
import { invalidateClientCache } from '@/core/client-cache'
import { invalidateEnabledOptionalToolsCache } from '@/lib/tools-settings'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import { UI_LAYOUT_STORAGE_KEY } from '@/lib/ui-layout'
import { jsonResponse, stubFetch } from '@/tests/helpers/boundary'
import { replaceComposerText, waitForComposerEditor } from '../helpers/composer-editor'

// The pages run on Next's App Router loader; outside Next the name resolves to the Pages Router one,
// which hands a component's ref a retry() instead of the component.
vi.mock('next/dynamic', async () => {
  const loader = await import('next/dist/shared/lib/app-dynamic')
  return { default: (loader.default as { default?: unknown }).default ?? loader.default }
})

vi.mock('next/navigation', async importOriginal => ({
  ...(await importOriginal<typeof import('next/navigation')>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  usePathname: () => '/chat',
  useSearchParams: () => new URLSearchParams(window.location.search),
}))

type Json = Record<string, unknown>

class Socket extends EventTarget {
  static OPEN = 1
  static all: Socket[] = []
  readyState = 0
  commands: Json[] = []
  constructor() {
    super()
    Socket.all.push(this)
    queueMicrotask(() => {
      this.readyState = 1
      this.dispatchEvent(new Event('open'))
    })
  }
  send(raw: string) {
    this.commands.push(JSON.parse(raw))
  }
  close() {
    this.readyState = 3
  }
}

const commands = () =>
  Socket.all.flatMap(socket => socket.commands).filter(command => command.type === 'start_turn')

let seq = 0
async function receive(type: string, content: string, metadata: Json = {}) {
  await act(async () => {
    Socket.all.at(-1)!.dispatchEvent(
      new MessageEvent('message', {
        data: JSON.stringify({
          protocol_version: '9.0',
          type,
          source: 'chat',
          stage: 'responding',
          content,
          metadata,
          turn_id: 'turn-1',
          seq: ++seq,
          timestamp: seq,
        }),
      })
    )
  })
}

beforeEach(() => {
  initI18n('en')
  invalidateClientCache('')
  invalidateEnabledOptionalToolsCache()
  localStorage.clear()
  sessionStorage.clear()
  localStorage.setItem(UI_LAYOUT_STORAGE_KEY, 'classic')
  window.history.replaceState(null, '', '/chat')
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  Socket.all = []
  seq = 0
  vi.stubGlobal('WebSocket', Socket)
  stubFetch(request => {
    if (request.pathname === '/api/auth/status') {
      return jsonResponse({ enabled: false, authenticated: true })
    }
    if (request.pathname === '/api/capabilities/registered') {
      return jsonResponse({
        capabilities: [
          { id: 'chat', available: true },
          { id: 'solve', available: true },
          { id: 'deep_research', available: true },
          { id: 'tm_mastery', available: true },
          { id: 'mastery_path', available: true },
        ],
      })
    }
    if (request.pathname === '/api/settings/workspace/registrations') {
      return jsonResponse({ workspaces: [] })
    }
    if (request.pathname === '/api/knowledge-bases/list') return jsonResponse([])
    if (request.pathname === '/api/tools') {
      return jsonResponse({ enabled_optional_tools: [], tools: [] })
    }
    return undefined
  })
})

afterEach(() => {
  vi.unstubAllGlobals()
  localStorage.clear()
  sessionStorage.clear()
  window.history.replaceState(null, '', '/')
})

function renderPage() {
  return render(
    <AppShellProvider>
      <ChatStateAdapterProvider>
        <ChatWorkspace />
      </ChatStateAdapterProvider>
    </AppShellProvider>
  )
}

async function sendQuestion() {
  renderPage()
  const input = await waitForComposerEditor()
  replaceComposerText(input, 'Explain limits')
  fireEvent.keyDown(input, { key: 'Enter' })
  await waitFor(() => expect(commands()).toHaveLength(1))
}

it('resends the original question after a failed answer', async () => {
  await sendQuestion()
  await receive('error', 'Answer unavailable', { turn_terminal: true, status: 'failed' })
  const answer = document.querySelector<HTMLElement>('[data-chat-message-role="assistant"]')!
  const resend = await within(answer).findByLabelText('Resend', { selector: 'button' })
  expect(answer).toHaveTextContent('Answer unavailable')
  fireEvent.click(resend)
  await waitFor(() => expect(commands()).toHaveLength(2))
  expect(commands()[1]).toMatchObject({ content: 'Explain limits' })
  expect(document.querySelectorAll('[data-chat-message-role="user"]')).toHaveLength(1)
})

it('shows no resend while answering or after a successful answer', async () => {
  await sendQuestion()
  await receive('content', 'A limit describes approaching a value.')
  expect(await screen.findByText('A limit describes approaching a value.')).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Resend' })).toBeNull()
  await receive('done', '', { status: 'completed' })
  expect(await screen.findByText('Reply complete')).toBeInTheDocument()
  expect(await screen.findByRole('button', { name: 'Regenerate' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Resend' })).toBeNull()
})

it('shows available actions in normal mode', async () => {
  renderPage()
  fireEvent.click(await screen.findByRole('button', { name: 'Chat' }))
  expect(await screen.findByRole('button', { name: /Solve/ })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: /More Capabilities/ }))
  expect(await screen.findByRole('button', { name: /Research/ })).toBeVisible()
  expect(screen.queryByRole('button', { name: /Course|Mastery Path/ })).toBeNull()
})

it('offers no action selector in learning mode', async () => {
  window.history.replaceState(null, '', '/chat?mode=learning')
  renderPage()
  await waitForComposerEditor()
  expect(screen.queryByRole('button', { name: /^(Chat|Course|Study|Mastery Path)$/ })).toBeNull()
  expect(screen.queryByRole('button', { name: /Solve|Research|More Capabilities/ })).toBeNull()
})
