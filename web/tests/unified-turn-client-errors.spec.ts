// Modified by the Gradus project, 2026.
import { expect, it, vi } from 'vitest'
import { UnifiedTurnClient } from '@/features/chat/transport/UnifiedTurnClient'
import type { ServerEvent } from '@/contracts/generated/turn-protocol'

const fixture = vi.hoisted(() => ({
  receive: (_event: ServerEvent) => {},
  send: vi.fn(),
}))
vi.mock('@/features/chat/transport/TurnRuntimeClient', () => ({
  TurnRuntimeClient: class {
    constructor(options: { onEvent: (event: ServerEvent) => void }) { fixture.receive = options.onEvent }
    send = fixture.send
  },
}))

it('surfaces a rejected start as a terminal error instead of leaving the composer streaming', () => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  fixture.receive({ type: 'protocol_error', protocol_version: '8.0', error_code: 'start_turn_rejected', message: 'The conversation workspace changed. Reload the conversation.', retryable: true, session_id: 'chat', turn_id: '' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    type: 'error', content: 'The conversation workspace changed. Reload the conversation.', session_id: 'chat',
    metadata: expect.objectContaining({ turn_terminal: true, status: 'failed', reason: 'start_turn_rejected' }),
  }))
})

it.each(['regenerate_busy', 'conversation_changed'])('ends the turn when a regenerate is refused with %s', (error_code) => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  fixture.receive({ type: 'protocol_error', protocol_version: '8.0', error_code, message: 'why', retryable: true, session_id: 'chat', turn_id: '' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    type: 'error', content: 'why', metadata: expect.objectContaining({ turn_terminal: true, reason: error_code }),
  }))
})

it('surfaces a replay failure without declaring the backend turn finished', () => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  fixture.receive({ type: 'protocol_error', protocol_version: '8.0', error_code: 'subscription_failed', message: 'Retry subscription', retryable: true, session_id: 'chat', turn_id: 'turn' })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'error', metadata: expect.objectContaining({ turn_terminal: false }) }))
})

it('sends a message saved by a page of an older version under the current version', () => {
  const saved = { type: 'start_turn', content: 'kept across a refresh', protocol_version: '6.0' }
  new UnifiedTurnClient(vi.fn()).send(saved as unknown as Parameters<UnifiedTurnClient['send']>[0])
  expect(fixture.send).toHaveBeenCalledWith({ ...saved, protocol_version: '8.0' })
})

it('ends a start refused for its files and names them', () => {
  const onEvent = vi.fn()
  new UnifiedTurnClient(onEvent)
  const attachments = [{ type: 'upload', upload_id: 'u1' }]
  fixture.receive({ type: 'protocol_error', protocol_version: '8.0', error_code: 'attachment_unavailable', message: 'gone', retryable: false, session_id: 'chat', turn_id: '', metadata: { attachments } })
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({
    metadata: expect.objectContaining({ turn_terminal: true, reason: 'attachment_unavailable', attachments }),
  }))
})
