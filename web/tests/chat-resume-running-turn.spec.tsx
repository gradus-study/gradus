// Modified by the Gradus project, 2026.
// A page refresh while a turn is still running must put the
// conversation back into "generating", keep receiving the turn, and show the
// stage the turn has reached. The server side (subscribe_turn replay) already
// exists; this drives the real adapter and message list against a fake socket.
import { act, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'
import { ChatMessageList } from '@/features/chat/messages'
import { initI18n } from '@/i18n/init'

initI18n('en')

const NOW = Date.UTC(2026, 11, 27, 3, 4, 5) / 1000
const fixture = vi.hoisted(() => ({
  sent: [] as Array<Record<string, unknown>>,
  emit: undefined as undefined | ((event: Record<string, unknown>) => void),
  session: undefined as undefined | Record<string, unknown>,
}))

vi.mock('@/core/turn/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
    constructor(emit: (event: Record<string, unknown>) => void) {
      fixture.emit = emit
    }
    get connected() {
      return true
    }
    connect() {}
    disconnect() {}
    send(message: Record<string, unknown>) {
      fixture.sent.push(message)
    }
    sendAwaitingAck(message: Record<string, unknown>) {
      fixture.sent.push(message)
      return Promise.resolve(true)
    }
    setResumeState() {}
  },
}))

vi.mock('@/lib/session-api', () => ({
  supportsSubmissionReplacement: async () => true,
  getSession: async (sessionId: string) => ({
    ...JSON.parse(JSON.stringify(fixture.session)),
    session_id: sessionId,
    id: sessionId,
  }),
  getMessageTrace: async () => ({ session_id: '', message_id: 0, events: [], total: 0 }),
  updateBranchSelection: async () => ({}),
}))

function runningSession(capability: 'chat' | 'tm_mastery', withEarlierAnswer: boolean) {
  const messages: Array<Record<string, unknown>> = []
  if (withEarlierAnswer) {
    messages.push(
      {
        id: 1,
        session_id: 's1',
        role: 'user',
        content: 'first',
        events: [],
        attachments: [],
        created_at: 1,
        parent_message_id: null,
      },
      {
        id: 2,
        session_id: 's1',
        role: 'assistant',
        content: 'first answer',
        events: [],
        attachments: [],
        created_at: 2,
        parent_message_id: 1,
      }
    )
  }
  const userId = withEarlierAnswer ? 3 : 1
  messages.push({
    id: userId,
    session_id: 's1',
    role: 'user',
    content: 'explain limits',
    events: [],
    attachments: [],
    created_at: 3,
    parent_message_id: withEarlierAnswer ? 2 : null,
  })
  return {
    id: 's1',
    session_id: 's1',
    title: 'Chat',
    created_at: 1,
    updated_at: NOW,
    status: 'running',
    active_turns: [{ turn_id: 'turn-live', status: 'running' }],
    preferences: { capability },
    messages,
  }
}

function progress(seq: number, stage: string, content = 'A description in any language') {
  return {
    type: 'progress',
    source: 'tm_mastery',
    stage,
    content,
    turn_id: 'turn-live',
    seq,
    timestamp: NOW,
    metadata: { tm_event: 'status', tm_done: false },
  }
}

function Harness() {
  const { state, loadSession } = useChatStateAdapter()
  return (
    <>
      <button onClick={() => void loadSession('s1')}>Load</button>
      <div data-testid="streaming">{String(state.isStreaming)}</div>
      <ChatMessageList
        messages={state.messages}
        isStreaming={state.isStreaming}
        sessionId={state.sessionId}
        onCopyAssistantMessage={async () => undefined}
        onRegenerateMessage={() => undefined}
      />
    </>
  )
}

async function load() {
  render(
    <ChatStateAdapterProvider>
      <Harness />
    </ChatStateAdapterProvider>
  )
  await act(async () => {
    screen.getByText('Load').click()
  })
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW * 1000)
  localStorage.clear()
  sessionStorage.clear()
  fixture.sent = []
  fixture.emit = undefined
})
afterEach(() => vi.useRealTimers())

for (const capability of ['chat', 'tm_mastery'] as const) {
  it(`resumes a running ${capability} turn with the generating row before any event arrives`, async () => {
    fixture.session = runningSession(capability, true)
    await load()
    expect(fixture.sent).toContainEqual({
      type: 'subscribe_turn',
      turn_id: 'turn-live',
      after_seq: 0,
    })
    expect(screen.getByTestId('streaming')).toHaveTextContent('true')
    // The new turn has no assistant row yet: the status belongs under the
    // new question, not on the previous, finished answer.
    const status = screen.getAllByRole('status').at(-1) as HTMLElement
    expect(status).toHaveTextContent(/Reasoning/)
    const rows = Array.from(document.querySelectorAll('[data-chat-message-role]'))
    expect(rows.at(-1)).toHaveAttribute('data-chat-message-role', 'assistant')
    expect(rows.at(-1)).toContainElement(status)
  })

  it(`finishes a resumed ${capability} turn with the full reply`, async () => {
    fixture.session = runningSession(capability, false)
    await load()
    await act(async () => {
      fixture.emit?.(progress(1, 'retrieval'))
      fixture.emit?.({
        type: 'content',
        source: 'tm_mastery',
        stage: 'responding',
        content: 'A limit is ',
        turn_id: 'turn-live',
        seq: 2,
        timestamp: NOW,
        metadata: {},
      })
      fixture.emit?.({
        type: 'content',
        source: 'tm_mastery',
        stage: 'responding',
        content: 'a value.',
        turn_id: 'turn-live',
        seq: 3,
        timestamp: NOW,
        metadata: {},
      })
    })
    expect(screen.getByTestId('streaming')).toHaveTextContent('true')
    // The reply is revealed progressively while it streams.
    expect(await screen.findByText(/A limit is a value\./)).toBeInTheDocument()
    await act(async () => {
      fixture.emit?.({
        type: 'done',
        source: 'chat',
        stage: 'responding',
        content: '',
        turn_id: 'turn-live',
        seq: 4,
        timestamp: NOW,
        metadata: { status: 'completed', user_message_id: 1, assistant_message_id: 2 },
      })
    })
    expect(screen.getByTestId('streaming')).toHaveTextContent('false')
    expect(await screen.findByText(/A limit is a value\./)).toBeInTheDocument()
  })
}

const STAGES: Array<[string, RegExp]> = [
  ['progress_review', /Recalling your progress/],
  ['planning', /Planning/],
  ['retrieval', /Searching/],
  ['writing', /Writing/],
  ['review', /Checking/],
  ['output', /Finishing/],
]

it('shows the stage the turn has reached, and the stage it reached before a refresh', async () => {
  fixture.session = runningSession('tm_mastery', false)
  await load()
  for (const [index, [stage, label]] of STAGES.entries()) {
    await act(async () => {
      fixture.emit?.(progress(index + 1, stage))
    })
    expect(screen.getByRole('status')).toHaveTextContent(label)
  }
  // Description text must never supply a missing or unknown stage.
  await act(async () => {
    fixture.emit?.(progress(99, '', '正在撰写讲解内容'))
  })
  expect(screen.getByRole('status')).toHaveTextContent(/Reasoning/)
})

it('replays the stages after a reload and lands on the current one', async () => {
  fixture.session = runningSession('tm_mastery', false)
  await load()
  // A reload re-subscribes from 0: the whole backlog arrives in one go.
  await act(async () => {
    fixture.emit?.(progress(1, 'progress_review'))
    fixture.emit?.(progress(2, 'planning'))
    fixture.emit?.(progress(3, 'retrieval'))
  })
  expect(screen.getByRole('status')).toHaveTextContent(/Searching/)
})
