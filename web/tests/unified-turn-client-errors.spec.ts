// Modified by the Gradus project, 2026.
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { UnifiedTurnClient } from '@/features/chat/transport/UnifiedTurnClient'
import type { ServerEvent } from '@/contracts/generated/turn-protocol'

/** The browser's WebSocket: it opens at once and keeps what the page sends. */
class Socket extends EventTarget {
  static all: Socket[] = []
  readyState = 0
  sent: unknown[] = []
  constructor() {
    super()
    Socket.all.push(this)
    queueMicrotask(() => {
      this.readyState = 1
      this.dispatchEvent(new Event('open'))
    })
  }
  send(raw: string) {
    this.sent.push(JSON.parse(raw))
  }
  close() {
    this.readyState = 3
  }
}

beforeEach(() => {
  Socket.all = []
  vi.stubGlobal('WebSocket', Socket)
})
afterEach(() => {
  vi.unstubAllGlobals()
})

const settle = () => new Promise(resolve => setTimeout(resolve, 0))

/** A client with an open connection, and the server's side of it. */
async function connected() {
  const onEvent = vi.fn()
  const client = new UnifiedTurnClient(onEvent)
  client.connect()
  await settle()
  const socket = Socket.all.at(-1)!
  const receive = (event: ServerEvent) =>
    socket.dispatchEvent(new MessageEvent('message', { data: JSON.stringify(event) }))
  return { client, onEvent, socket, receive }
}

it('surfaces a rejected start as a terminal error instead of leaving the composer streaming', async () => {
  const { onEvent, receive } = await connected()
  receive({ type: 'protocol_error', protocol_version: '8.0', error_code: 'start_turn_rejected', message: 'The conversation workspace changed. Reload the conversation.', retryable: true, session_id: 'chat', turn_id: '' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    type: 'error', content: 'The conversation workspace changed. Reload the conversation.', session_id: 'chat',
    metadata: expect.objectContaining({ turn_terminal: true, status: 'failed', reason: 'start_turn_rejected' }),
  }))
})

it.each(['regenerate_busy', 'conversation_changed'])('ends the turn when a regenerate is refused with %s', async (error_code) => {
  const { onEvent, receive } = await connected()
  receive({ type: 'protocol_error', protocol_version: '8.0', error_code, message: 'why', retryable: true, session_id: 'chat', turn_id: '' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    type: 'error', content: 'why', metadata: expect.objectContaining({ turn_terminal: true, reason: error_code }),
  }))
})

it('surfaces a replay failure without declaring the backend turn finished', async () => {
  const { onEvent, receive } = await connected()
  receive({ type: 'protocol_error', protocol_version: '8.0', error_code: 'subscription_failed', message: 'Retry subscription', retryable: true, session_id: 'chat', turn_id: 'turn' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'error', metadata: expect.objectContaining({ turn_terminal: false }) }))
})

it('sends a message saved by a page of an older version under the current version', async () => {
  const saved = { type: 'start_turn', content: 'kept across a refresh', protocol_version: '6.0' }
  const { client, socket } = await connected()
  client.send(saved as unknown as Parameters<UnifiedTurnClient['send']>[0])
  await settle()
  expect(socket.sent).toContainEqual(expect.objectContaining({ ...saved, protocol_version: '8.0' }))
  expect(socket.sent).not.toContainEqual(expect.objectContaining({ protocol_version: '6.0' }))
})

it('ends a start refused for its files and names them', async () => {
  const { onEvent, receive } = await connected()
  const attachments = [{ type: 'upload', upload_id: 'u1' }]
  receive({ type: 'protocol_error', protocol_version: '8.0', error_code: 'attachment_unavailable', message: 'gone', retryable: false, session_id: 'chat', turn_id: '', metadata: { attachments } })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    metadata: expect.objectContaining({ turn_terminal: true, reason: 'attachment_unavailable', attachments }),
  }))
})
