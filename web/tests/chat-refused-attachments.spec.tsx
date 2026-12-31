import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'

import { AttachmentsRefusedError } from '@/core/turn/attachments'
import { initI18n } from '@/i18n/init'
import { readFailedSubmissions, storeFailedSubmission } from '@/core/turn/failed-submissions'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'

initI18n('en')

type Event = Record<string, unknown>
const fixture = vi.hoisted(() => ({
  sent: [] as Record<string, unknown>[],
  emit: (_event: Record<string, unknown>) => {},
  replace: vi.fn(),
  session: null as Record<string, unknown> | null,
}))

vi.mock('@/core/turn/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
    connected = true
    constructor(emit: (event: Event) => void) {
      fixture.emit = emit
    }
    connect() {}
    disconnect() {}
    setResumeState() {}
    send(message: Record<string, unknown>) {
      fixture.sent.push(message)
    }
    async sendAwaitingAck(message: Record<string, unknown>) {
      fixture.sent.push(message)
      return true
    }
  },
}))
vi.mock('@/lib/session-api', () => ({
  supportsSubmissionReplacement: async () => true,
  ConversationChangedError: class extends Error {},
  replaceSubmission: fixture.replace,
  getSession: async () => structuredClone(fixture.session),
}))

const { ChatStateAdapterProvider, useChatStateAdapter } =
  await import('@/features/chat/ChatStateAdapter')

let page: { current: ReturnType<typeof useChatStateAdapter> }

const upload = (id: string) => ({ type: 'file', filename: `${id}.pdf`, id, upload: true })
const message = (id: number, role: string, parent: number | null, over = {}) => ({
  id,
  session_id: 's1',
  role,
  content: role,
  events: [],
  attachments: [],
  created_at: id,
  parent_message_id: parent,
  ...over,
})
const refusal = (code: string, attachments?: unknown) => ({
  type: 'error',
  source: 'transport',
  stage: '',
  content: 'server text',
  timestamp: 1,
  metadata: { reason: code, turn_terminal: true, status: 'failed', attachments },
})
const starts = () => fixture.sent.filter(item => item.type === 'start_turn')
beforeEach(async () => {
  localStorage.clear()
  sessionStorage.clear()
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  fixture.sent = []
  fixture.replace.mockReset()
  fixture.session = {
    id: 's1',
    session_id: 's1',
    title: 'Chat',
    created_at: 1,
    updated_at: 1,
    status: 'completed',
    messages: [message(1, 'user', null), message(2, 'assistant', 1)],
    preferences: {},
  }
})
const renderPage = () => {
  page = renderHook(useChatStateAdapter, { wrapper: ChatStateAdapterProvider }).result
}
const open = () => {
  return act(async () => void (await page.current.loadSession('s1')))
}

it('gives a refused message back with the files that can still be sent', async () => {
  renderPage()
  await open()
  await act(async () => page.current.sendMessage('look', [upload('u1'), upload('u2')]))
  expect(starts()[0].attachments).toEqual([
    { type: 'upload', upload_id: 'u1' },
    { type: 'upload', upload_id: 'u2' },
  ])
  await act(async () =>
    fixture.emit(refusal('attachment_unavailable', [{ type: 'upload', upload_id: 'u1' }]))
  )
  expect(page.current.returnedMessage).toMatchObject({
    sessionKey: 's1',
    content: 'look',
    attachments: [{ id: 'u2' }],
    missing: ['u1.pdf'],
  })
  expect(page.current.returnedMessage?.edit).toBeUndefined()
  expect(page.current.state.messages.map(item => item.id)).toEqual([1, 2])
  expect(page.current.state.submissionFailed).toBe(false)
  expect(readFailedSubmissions('s1')).toEqual([])

  await act(async () => page.current.sendMessage('look', page.current.returnedMessage?.attachments))
  expect(starts()[1].client_submission_id).not.toBe(starts()[0].client_submission_id)
})

it('remembers which message a refused edit was to replace', async () => {
  renderPage()
  await open()
  await act(async () => void (await page.current.editMessage(1, 'better')))
  expect(starts()[0].edited_message_id).toBe(1)
  await act(async () => fixture.emit(refusal('attachment_size_exceeded')))
  expect(page.current.returnedMessage).toMatchObject({
    content: 'better',
    missing: [],
    edit: { messageId: 1, parentMessageId: null },
  })
})

it('names a file as sent once its message was admitted, and shows it from there', async () => {
  renderPage()
  await open()
  await act(async () => page.current.sendMessage('look', [upload('u1')]))
  await act(async () =>
    fixture.emit({
      type: 'session',
      source: '',
      stage: '',
      content: '',
      session_id: 's1',
      turn_id: 't1',
      metadata: { session_id: 's1', turn_id: 't1' },
      timestamp: 1,
    })
  )
  const url = '/files/attachments/s1/u1/u1.pdf'
  expect(page.current.state.messages.at(-2)?.attachments).toMatchObject([{ id: 'u1', url }])
  await act(async () =>
    fixture.emit({
      type: 'done',
      source: '',
      stage: '',
      content: '',
      session_id: 's1',
      turn_id: 't1',
      metadata: { status: 'completed', user_message_id: 3, assistant_message_id: 4 },
      timestamp: 2,
    })
  )
  await act(async () => page.current.sendMessage('again', [upload('u1')]))
  expect(starts()[1].attachments).toEqual([{ type: 'sent', id: 'u1' }])
})

it('replaces a message stored by an older page instead of repeating its request', async () => {
  renderPage()
  storeFailedSubmission('s1', {
    submissionId: 'old',
    content: 'unsent',
    requestSnapshot: {
      content: 'unsent',
      capability: 'chat',
      submissionRequest: { protocol_version: '7.0', client_submission_id: 'old' },
    },
  })
  fixture.replace.mockImplementation(async (_id, request) => ({
    status: 'started', session_id: 's1', submission_id: request.client_submission_id,
    turn: { id: 't1', status: 'running' },
  }))
  await open()
  const row = page.current.state.messages.at(-1)!
  await act(async () => void (await page.current.retryFailedSubmission(row.id!)))
  expect(starts()).toEqual([])
  expect(fixture.replace).toHaveBeenCalledExactlyOnceWith(
    'old',
    expect.objectContaining({ protocol_version: '9.0', content: 'unsent' }),
    expect.any(AbortSignal),
    { intent: 'retry', predecessorId: undefined }
  )
})

it('gives an unsent message back when its replacement is refused for its files', async () => {
  renderPage()
  storeFailedSubmission('s1', {
    submissionId: 'old',
    content: 'unsent',
    requestSnapshot: { content: 'unsent', capability: 'chat', attachments: [upload('u1')] },
  })
  fixture.replace.mockRejectedValue(new AttachmentsRefusedError([{ upload_id: 'u1' }]))
  await open()
  const row = page.current.state.messages.at(-1)!
  await act(async () => void (await page.current.editMessage(row.id!, 'reworded')))
  expect(page.current.returnedMessage).toMatchObject({ content: 'reworded', missing: ['u1.pdf'] })
  expect(readFailedSubmissions('s1')).toEqual([])
  expect(page.current.state.messages).toHaveLength(2)
})

it('keeps a refused replacement unsent in its conversation when another one is open by then', async () => {
  renderPage()
  storeFailedSubmission('s1', {
    submissionId: 'old',
    content: 'unsent',
    requestSnapshot: { content: 'unsent', capability: 'chat', attachments: [upload('u1')] },
  })
  let refuse!: (error: unknown) => void
  fixture.replace.mockReturnValue(new Promise((_resolve, reject) => (refuse = reject)))
  await open()
  const row = page.current.state.messages.at(-1)!
  let editing!: Promise<unknown>
  await act(async () => {
    editing = Promise.resolve(page.current.editMessage(row.id!, 'reworded'))
    await vi.waitFor(() => expect(fixture.replace).toHaveBeenCalled())
  })
  await act(async () => void page.current.newSession())
  await act(async () => {
    refuse(new AttachmentsRefusedError([{ upload_id: 'u1' }]))
    await editing
  })
  // Not given back into the composer of the other conversation.
  expect(page.current.returnedMessage).toBeNull()
  const [kept, ...others] = readFailedSubmissions('s1')
  expect(others).toEqual([])
  expect(kept).toMatchObject({ content: 'reworded' })
  expect(kept.submissionId).not.toBe('old')
  expect(kept.requestSnapshot).not.toHaveProperty('replacesSubmissionId')

  await open()
  expect(page.current.state.messages.map(item => item.content)).toEqual([
    'user',
    'assistant',
    'reworded',
  ])
})
