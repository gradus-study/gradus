import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'

const mocks = vi.hoisted(() => ({
  getSession: vi.fn(),
  requests: [] as Record<string, unknown>[],
}))

vi.mock('@/lib/session-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/session-api')>()),
  getSession: mocks.getSession,
}))

vi.mock('@/features/chat/transport/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
    connected = true
    connect() {}
    disconnect() {}
    setResumeState() {}
    send(message: Record<string, unknown>) {
      mocks.requests.push(message)
    }
  },
}))

function Harness() {
  const { state, loadSession, sendMessage } = useChatStateAdapter()
  return (
    <>
      <button onClick={() => void loadSession('session-1')}>Load</button>
      <button onClick={() => sendMessage('Hello')}>Send</button>
      <output data-testid="session">{state.sessionId ?? 'draft'}</output>
      <output data-testid="answerer">{state.answerBy ?? 'default'}</output>
      <output data-testid="snapshot">{JSON.stringify(state.messages[0]?.requestSnapshot ?? {})}</output>
    </>
  )
}

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  mocks.requests.length = 0
  mocks.getSession.mockReset()
})

it('loads a legacy snapshot without reviving partner inputs', async () => {
  const saved = {
    content: 'Original question',
    config: {
      consult_partner_id: 'retired',
      partner_discussion_group_id: 'retired-group',
      partner_group_references: [{ group_id: 'retired-group', session_key: 's1' }],
      answer_by: 'partner:retired',
    },
    answerBy: 'partner:retired',
    partnerGroupReferences: [{ group_id: 'retired-group', session_key: 's1' }],
    historyReferences: ['earlier-session', 'partner:retired:web:s1'],
  }
  mocks.getSession.mockResolvedValue({
    id: 'session-1', session_id: 'session-1', title: 'Legacy chat',
    status: 'completed', created_at: 1, updated_at: 1,
    preferences: { answer_by: 'partner:retired' },
    messages: [{
      id: 1, role: 'user', content: 'Original question',
      metadata: { request_snapshot: saved },
    }],
  })
  render(<ChatStateAdapterProvider><Harness /></ChatStateAdapterProvider>)
  fireEvent.click(screen.getByText('Load'))
  await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('session-1'))
  const snapshot = JSON.parse(screen.getByTestId('snapshot').textContent ?? '{}')
  expect(snapshot.config ?? {}).toEqual({})
  expect(snapshot.historyReferences).toEqual(['earlier-session'])
  expect(snapshot.partnerGroupReferences).toBeUndefined()
  expect(saved.config.answer_by).toBe('partner:retired')
})

it.each([
  ['partner:retired', null],
  ['unknown:retired', null],
  ['subagent:', null],
  ['subagent:Codex', 'subagent:Codex'],
] as const)('restores %s and sends with the restored answerer', async (stored, expected) => {
  mocks.getSession.mockResolvedValue({
    id: 'session-1',
    session_id: 'session-1',
    title: 'Restored chat',
    status: 'completed',
    created_at: 1,
    updated_at: 1,
    messages: [],
    preferences: { answer_by: stored },
  })
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>
  )
  fireEvent.click(screen.getByText('Load'))
  await waitFor(() => expect(screen.getByTestId('session')).toHaveTextContent('session-1'))
  expect(screen.getByTestId('answerer')).toHaveTextContent(expected ?? 'default')

  fireEvent.click(screen.getByText('Send'))
  const starts = mocks.requests.filter(request => request.type === 'start_turn')
  expect(starts).toHaveLength(1)
  expect(starts[0].answer_by ?? null).toBe(expected)
})
