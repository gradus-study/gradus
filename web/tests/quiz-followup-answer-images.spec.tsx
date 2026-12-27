import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'

const fixture = vi.hoisted(() => ({
  sent: [] as Record<string, unknown>[],
  emit: (_event: Record<string, unknown>) => {},
  upload: vi.fn(),
}))
vi.mock('react-i18next', () => {
  const t = (key: string) => key
  return { useTranslation: () => ({ t }) }
})
vi.mock('@/core/turn/UnifiedTurnClient', () => ({
  UnifiedTurnClient: class {
    connected = true
    constructor(emit: (event: Record<string, unknown>) => void) {
      fixture.emit = emit
    }
    connect() {}
    disconnect() {}
    send(message: Record<string, unknown>) {
      fixture.sent.push(message)
    }
  },
}))
vi.mock('@/core/turn/file-uploads', async importOriginal => ({
  ...(await importOriginal<typeof import('@/core/turn/file-uploads')>()),
  uploadFile: fixture.upload,
}))

import {
  QuizFollowupProvider,
  type SendMessageInput,
  useFollowupThread,
  useQuizFollowupController,
} from '@/context/QuizFollowupContext'

const useFollowup = () => ({
  controller: useQuizFollowupController(),
  thread: useFollowupThread('q1'),
})
let page: { current: ReturnType<typeof useFollowup> }

const chosen = { type: 'file', filename: 'notes.pdf', id: 'n1', upload: true }
const input: SendMessageInput = {
  questionKey: 'q1',
  content: 'why?',
  attachments: [chosen],
  answerImages: [
    { id: 'i', base64: btoa('png'), url: null, filename: 'answer.png', mime: 'image/png' },
  ],
}

beforeEach(() => {
  fixture.sent = []
  fixture.upload.mockReset().mockResolvedValue({ upload_id: 'a1' })
})

it('uploads the pictures of the answer before the first message', async () => {
  page = renderHook(useFollowup, { wrapper: QuizFollowupProvider }).result
  await act(async () => page.current.controller.sendMessage(input))
  expect(fixture.sent[0].attachments).toEqual([
    { type: 'upload', upload_id: 'a1' },
    { type: 'upload', upload_id: 'n1' },
  ])
  await act(async () =>
    fixture.emit({ type: 'session', session_id: 's1', turn_id: 't1', metadata: {} })
  )
  await act(async () => fixture.emit({ type: 'done', session_id: 's1', turn_id: 't1' }))
  await act(async () => page.current.controller.sendMessage({ ...input, answerImages: [] }))
  expect(fixture.sent[1].attachments).toEqual([{ type: 'sent', id: 'n1' }])
})

it('gives the message back when a picture does not arrive', async () => {
  page = renderHook(useFollowup, { wrapper: QuizFollowupProvider }).result
  fixture.upload.mockRejectedValue(new Error('offline'))
  await act(async () => page.current.controller.sendMessage(input))
  expect(fixture.sent).toEqual([])
  expect(page.current.thread).toMatchObject({
    isStreaming: false,
    messages: [],
    returned: { content: 'why?', attachments: [chosen] },
  })
  expect(page.current.thread.error).toMatch(/pictures of your answer/)
})

it('gives a refused message back without the file that is gone', async () => {
  page = renderHook(useFollowup, { wrapper: QuizFollowupProvider }).result
  await act(async () => page.current.controller.sendMessage(input))
  await act(async () =>
    fixture.emit({
      type: 'error',
      metadata: {
        reason: 'attachment_unavailable',
        attachments: [{ type: 'upload', upload_id: 'n1' }],
      },
    })
  )
  expect(page.current.thread).toMatchObject({
    messages: [],
    returned: { content: 'why?', attachments: [] },
  })
})
