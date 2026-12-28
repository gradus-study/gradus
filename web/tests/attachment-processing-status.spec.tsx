// Modified by the Gradus project, 2026.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import AttachmentProcessingStatus from '@/components/chat/home/AttachmentProcessingStatus'
import type { StreamEvent } from '@/core/turn/protocol'
import {
  selectAttachmentProcessing,
  type AttachmentProcessingItem,
} from '@/features/chat/selectors/attachment-processing'
import { ensureLanguage, initI18n } from '@/i18n/init'
import {
  getAttachmentParsing,
  retryAttachmentParsing,
} from '@/features/chat/api/attachment-parsing'

vi.mock('@/features/chat/api/attachment-parsing', () => ({
  retryAttachmentParsing: vi.fn(),
  getAttachmentParsing: vi.fn().mockResolvedValue(null),
}))

initI18n('en')

function progress(
  attachmentId: string,
  filename: string,
  phase: string,
  content: string
): StreamEvent {
  return {
    type: 'progress',
    source: 'attachment_parsing',
    stage: phase,
    content,
    timestamp: 1,
    metadata: {
      attachment_id: attachmentId,
      filename,
      phase,
    },
  } as StreamEvent
}

it('keeps one latest parser stage per attachment during a live turn', () => {
  const items = selectAttachmentProcessing(
    [
      {
        role: 'assistant',
        events: [
          progress('a', 'notes.pdf', 'pending', 'Waiting'),
          progress('b', 'scan.pdf', 'parsing', 'Parsing'),
          progress('a', 'notes.pdf', 'parsed', 'Parsed'),
        ],
      },
    ],
    true
  )

  expect(items).toEqual([
    {
      attachmentId: 'a',
      filename: 'notes.pdf',
      phase: 'parsed',
      detail: 'Parsed',
    },
    {
      attachmentId: 'b',
      filename: 'scan.pdf',
      phase: 'parsing',
      detail: 'Parsing',
    },
  ])
})

it('shows a sent PDF as waiting until the server reports on it', () => {
  const user = {
    role: 'user',
    attachments: [{ id: 'stored-a', filename: 'notes.pdf', mime_type: 'application/pdf' }],
  }
  expect(selectAttachmentProcessing([user, { role: 'assistant', events: [] }], true)).toEqual([
    { attachmentId: 'stored-a', filename: 'notes.pdf', phase: 'pending', detail: '' },
  ])

  const confirmed = selectAttachmentProcessing(
    [
      user,
      { role: 'assistant', events: [progress('stored-a', 'notes.pdf', 'pending', 'Waiting')] },
    ],
    true
  )
  expect(confirmed).toEqual([
    { attachmentId: 'stored-a', filename: 'notes.pdf', phase: 'pending', detail: 'Waiting' },
  ])
  render(<AttachmentProcessingStatus items={confirmed} />)
  expect(screen.getByText('Waiting to parse')).toBeVisible()
  expect(selectAttachmentProcessing([user, { role: 'assistant', events: [] }], false)).toEqual([])
})

it('keeps parsed state and parser failure details after the answer', () => {
  const items = selectAttachmentProcessing(
    [
      {
        role: 'assistant',
        events: [
          progress('a', 'notes.pdf', 'parsed', 'Done'),
          progress('b', 'scan.pdf', 'failed', 'Document parsing failed: parser offline'),
        ],
      },
    ],
    false
  )

  expect(items.map(item => item.filename)).toEqual(['notes.pdf', 'scan.pdf'])
  render(<AttachmentProcessingStatus items={items} />)
  expect(screen.getByRole('status', { name: 'Attachment processing' })).toBeVisible()
  expect(screen.getByText('scan.pdf')).toBeVisible()
  expect(screen.getByText('Document parsing failed')).toBeVisible()
  expect(screen.getByText('Failure details')).toBeVisible()
})

it('does not carry a previous turn failure into a later answer', () => {
  const items = selectAttachmentProcessing(
    [
      {
        role: 'assistant',
        events: [progress('a', 'notes.pdf', 'failed', 'Document parsing failed')],
      },
      { role: 'user', events: [] },
      { role: 'assistant', events: [] },
    ],
    false
  )

  expect(items).toEqual([])
})

it('labels successful completion clearly', () => {
  const item: AttachmentProcessingItem = {
    attachmentId: 'a',
    filename: 'notes.pdf',
    phase: 'parsed',
    detail: 'Document parsing completed',
  }
  render(<AttachmentProcessingStatus items={[item]} />)
  expect(screen.getAllByText('Document parsed').length).toBeGreaterThan(0)
})

it('retries a failed attempt and replaces the card state from server events', async () => {
  const item: AttachmentProcessingItem = {
    attachmentId: 'retry-doc',
    filename: 'retry.pdf',
    phase: 'failed',
    detail: '',
    requestId: 'old-request',
    sessionId: 'session',
    turnId: 'turn',
    retryable: true,
  }
  vi.mocked(retryAttachmentParsing).mockImplementation(async (_item, onProgress) => {
    onProgress({ ...item, phase: 'parsed', requestId: 'new-request' })
  })
  render(<AttachmentProcessingStatus items={[item]} />)
  fireEvent.click(screen.getByRole('button', { name: 'Retry parsing' }))
  await waitFor(() =>
    expect(retryAttachmentParsing).toHaveBeenCalledWith(item, expect.any(Function))
  )
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Retry parsing' })).toBeNull())
})

it('offers to read the missing pages again and says when that changed nothing', async () => {
  const event = progress('part', 'scan.pdf', 'parsed', '')
  Object.assign(event, { session_id: 'session', turn_id: 'turn' })
  Object.assign(event.metadata, {
    request_id: 'old-request',
    failure: { code: 'dependency_unavailable', message: 'offline', retryable: true },
    unread_pages: [1, 4],
  })
  const items = selectAttachmentProcessing([{ role: 'assistant', events: [event] }], false)
  expect(items[0].unreadPages).toBe(2)
  vi.mocked(retryAttachmentParsing).mockImplementationOnce(async (item, onProgress) => {
    onProgress({ ...item, phase: 'pending', unreadPages: 2 })
    onProgress(item)
  })
  render(<AttachmentProcessingStatus items={items} />)
  expect(screen.getByText('2 pages not read')).toBeVisible()
  // The file as a whole was read, so nothing about a failed file is shown.
  expect(screen.queryByText('Document parsed')).toBeNull()
  expect(screen.queryByText(/The file could not be read/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Retry parsing' }))
  expect(await screen.findByRole('alert')).toBeVisible()

  vi.mocked(retryAttachmentParsing).mockImplementationOnce(async (item, onProgress) => {
    onProgress({ ...item, phase: 'parsed', unreadPages: 1, requestId: 'new-request' })
  })
  fireEvent.click(await screen.findByRole('button', { name: 'Retry parsing' }))
  expect(await screen.findByText('1 page not read')).toBeVisible()
  expect(screen.queryByRole('alert')).toBeNull()
})

it('does not offer retries when the provider says the cause is not retryable', () => {
  render(
    <AttachmentProcessingStatus
      items={[
        {
          attachmentId: 'limit',
          filename: 'long.pdf',
          phase: 'failed',
          // Stored by earlier versions; it names a button that does not exist.
          detail: 'Attachment exceeds 150 pages; use Save to my materials.',
          failureCode: 'limit_exceeded',
          retryable: false,
        },
      ]}
    />
  )
  expect(
    screen.getByText(
      'This file has more than 150 pages without text, such as scans or pictures. You can open it, but these pages were not recognized, so they cannot be searched. Send screenshots of the pages you are asking about.'
    )
  ).toBeVisible()
  expect(screen.getByText('Too long to recognize')).toBeVisible()
  expect(screen.queryByText('Document parsing failed')).toBeNull()
  expect(screen.queryByText('Failure details')).toBeNull()
  expect(screen.queryByText(/Save to my materials/)).toBeNull()
  expect(screen.queryByRole('button', { name: 'Retry parsing' })).toBeNull()
})

it('tells the student what to do with a file that cannot be read', () => {
  render(
    <AttachmentProcessingStatus
      items={[
        {
          attachmentId: 'bomb',
          filename: 'scores.xlsx',
          phase: 'failed',
          detail: 'scores.xlsx unpacks to more than 300 MB; split it into smaller files',
          failureCode: 'invalid_document',
          retryable: false,
        },
      ]}
    />
  )
  expect(screen.getByText(/This file could not be read/)).toBeVisible()
  expect(screen.queryByRole('button', { name: 'Retry parsing' })).toBeNull()
})

it('explains that recognition is paused after its budget runs out in Chinese and English', async () => {
  const i18n = initI18n('en')
  const originalLanguage = i18n.language
  await ensureLanguage('zh')
  render(
    <AttachmentProcessingStatus
      items={[
        {
          attachmentId: 'quota',
          filename: 'scan.pdf',
          phase: 'failed',
          detail: 'OCR server budget exceeded.',
          failureCode: 'quota_exceeded',
          retryable: true,
        },
      ]}
    />
  )

  try {
    await act(async () => {
      await i18n.changeLanguage('zh')
    })
    expect(
      screen.getByText('文字识别的额度暂时用完，识别已暂停，请稍后再试。')
    ).toBeVisible()

    await act(async () => {
      await i18n.changeLanguage('en')
    })
    expect(
      screen.getByText(
        'Text recognition is paused for now because the reading budget has run out. Please try again later.'
      )
    ).toBeVisible()
  } finally {
    await act(async () => {
      await i18n.changeLanguage(originalLanguage)
    })
  }
})

it('never blames the file when the reader was busy or stopped', () => {
  const failed = {
    phase: 'failed' as const,
    failureCode: 'dependency_unavailable',
    retryable: true,
  }
  render(
    <AttachmentProcessingStatus
      items={[
        {
          ...failed,
          attachmentId: 'busy',
          filename: 'a.pptx',
          detail: 'Many files are being read right now. Please try again later.',
        },
        {
          ...failed,
          attachmentId: 'stopped',
          filename: 'b.pdf',
          detail: 'Attachment parsing failed. Please retry.',
        },
      ]}
    />
  )
  expect(screen.getAllByText(/Many files are being read right now/)).toHaveLength(1)
  expect(screen.getByText(/The file itself may be fine/)).toBeVisible()
  expect(screen.queryByText(/damaged/)).toBeNull()
})

const partlyRead: AttachmentProcessingItem = {
  attachmentId: 'part',
  filename: 'scan.pdf',
  phase: 'parsed',
  detail: '',
  requestId: 'old-request',
  sessionId: 'session',
  turnId: 'turn',
  retryable: true,
  unreadPages: 2,
}
const running: AttachmentProcessingItem = {
  ...partlyRead,
  phase: 'parsing',
  requestId: 'new-request',
  retryable: false,
}
const complete: AttachmentProcessingItem = {
  ...running,
  phase: 'parsed',
  unreadPages: undefined,
}

async function withFakeTime(run: (pass: (ms: number) => Promise<void>) => Promise<void>) {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.mocked(getAttachmentParsing).mockReset()
  vi.mocked(retryAttachmentParsing).mockReset()
  try {
    await run(ms => act(async () => void (await vi.advanceTimersByTimeAsync(ms))))
  } finally {
    vi.useRealTimers()
    vi.mocked(getAttachmentParsing).mockReset().mockResolvedValue(null)
  }
}

it('keeps asking after a failed status request, more slowly and not forever', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing)
      .mockResolvedValueOnce(running)
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue(complete)
    const view = render(<AttachmentProcessingStatus items={[running]} />)
    await pass(5_000)
    expect(screen.getByText('Document parsed')).toBeVisible()
    expect(getAttachmentParsing).toHaveBeenCalledTimes(3)
    view.unmount()

    vi.mocked(getAttachmentParsing).mockReset().mockRejectedValue(new Error('offline'))
    render(<AttachmentProcessingStatus items={[running]} />)
    await pass(10_000)
    expect(vi.mocked(getAttachmentParsing).mock.calls.length).toBeLessThan(7)
    await pass(3_600_000)
    expect(getAttachmentParsing).toHaveBeenCalledTimes(11)
  }))

it('follows a retry whose stream was cut off until it ends', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing)
      .mockResolvedValueOnce(partlyRead)
      .mockResolvedValueOnce(running)
      .mockResolvedValueOnce(running)
      .mockResolvedValue(complete)
    vi.mocked(retryAttachmentParsing).mockImplementation(async (_item, onProgress) => {
      onProgress(running)
      throw new Error('cut off')
    })
    render(<AttachmentProcessingStatus items={[partlyRead]} />)
    await pass(0)
    fireEvent.click(screen.getByRole('button', { name: 'Retry parsing' }))
    await pass(100)
    expect(screen.getByText('Document parser is processing')).toBeVisible()
    expect(screen.queryByRole('alert')).toBeNull()
    await pass(5_000)
    expect(screen.getByText('Document parsed')).toBeVisible()
  }))

it('shows the current state when the server refuses a retry as outdated', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing).mockResolvedValueOnce(partlyRead).mockResolvedValue(complete)
    vi.mocked(retryAttachmentParsing).mockRejectedValue(new Error('retry unavailable'))
    render(<AttachmentProcessingStatus items={[partlyRead]} />)
    await pass(0)
    fireEvent.click(screen.getByRole('button', { name: 'Retry parsing' }))
    await pass(100)
    expect(screen.getByText('Document parsed')).toBeVisible()
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry parsing' })).toBeNull()
  }))

it('says so when a refused retry left everything as it was', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing).mockResolvedValue(partlyRead)
    vi.mocked(retryAttachmentParsing).mockRejectedValue(new Error('retry unavailable'))
    render(<AttachmentProcessingStatus items={[partlyRead]} />)
    await pass(0)
    fireEvent.click(screen.getByRole('button', { name: 'Retry parsing' }))
    await pass(100)
    expect(screen.getByRole('alert')).toBeVisible()
    expect(screen.getByRole('button', { name: 'Retry parsing' })).toBeEnabled()
  }))

const inLibrary: AttachmentProcessingItem = { ...running, savedToLibrary: true }
const RECOGNIZING = 'Recognizing the text'
const calls = () => vi.mocked(getAttachmentParsing).mock.calls.length

function look(visible: boolean) {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(!visible)
  fireEvent(document, new Event('visibilitychange'))
}

it('follows recognition in the library for hours, ever more slowly, until it is done', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing).mockResolvedValue(inLibrary)
    render(<AttachmentProcessingStatus items={[inLibrary]} />)
    await pass(60_000)
    expect(screen.getByText(RECOGNIZING)).toBeVisible()
    expect(screen.queryByText('Document parser is processing')).toBeNull()
    expect(calls()).toBeGreaterThan(3)
    expect(calls()).toBeLessThan(9)
    await pass(7_200_000)
    const before = calls()
    expect(before).toBeLessThan(75)
    vi.mocked(getAttachmentParsing).mockResolvedValue({ ...complete, savedToLibrary: true })
    await pass(121_000)
    expect(calls()).toBe(before + 1)
    expect(screen.getByText('Document parsed')).toBeVisible()
    expect(screen.queryByText(RECOGNIZING)).toBeNull()
  }))

it('goes on after the answer has ended', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing).mockResolvedValue(inLibrary)
    const event = {
      ...progress('retry-doc', 'long.pdf', 'parsing', ''),
      session_id: 'session',
      turn_id: 'turn',
    } as StreamEvent
    event.metadata = { ...event.metadata, request_id: 'request', saved_to_library: true }
    const messages = [{ role: 'user' }, { role: 'assistant', events: [event] }]
    const view = render(
      <AttachmentProcessingStatus items={selectAttachmentProcessing(messages, true)} />
    )
    await pass(4_000)
    const before = calls()
    // More of the answer, then its end: the same file, not asked about anew each time.
    for (const streaming of [true, true, false]) {
      view.rerender(
        <AttachmentProcessingStatus items={selectAttachmentProcessing(messages, streaming)} />
      )
    }
    await pass(0)
    expect(calls()).toBe(before)
    await pass(30_000)
    expect(calls()).toBeGreaterThan(before)
    view.unmount()
  }))

const loaded = (sessionId: string | null = 'session') =>
  selectAttachmentProcessing(
    [
      {
        role: 'user',
        attachments: [
          { id: 'retry-doc', type: 'file', filename: 'long.pdf' },
          { id: 'photo', type: 'image', filename: 'a.jpg' },
        ],
      },
      // The server leaves the events of a turn out of a loaded conversation.
      { role: 'assistant', events: [] },
    ],
    false,
    sessionId
  )

it('asks about the files of the last message again after a reload', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing).mockResolvedValue(inLibrary)
    const view = render(<AttachmentProcessingStatus items={loaded()} />)
    expect(screen.queryByRole('status')).toBeNull()
    await pass(10_000)
    expect(calls()).toBeGreaterThan(1)
    expect(vi.mocked(getAttachmentParsing).mock.calls[0][0]).toMatchObject({
      attachmentId: 'retry-doc',
      sessionId: 'session',
    })
    expect(screen.getByText(RECOGNIZING)).toBeVisible()
    vi.mocked(getAttachmentParsing).mockResolvedValue({ ...complete, savedToLibrary: true })
    await pass(60_000)
    expect(screen.getByText('Document parsed')).toBeVisible()
    view.unmount()

    // Done long ago, never in the library, or not parsed at all: nothing to say.
    for (const state of [{ ...complete, savedToLibrary: true }, partlyRead, null]) {
      vi.mocked(getAttachmentParsing).mockReset().mockResolvedValue(state)
      const old = render(<AttachmentProcessingStatus items={loaded()} />)
      await pass(60_000)
      expect(calls()).toBe(1)
      expect(screen.queryByRole('status')).toBeNull()
      old.unmount()
    }
    expect(loaded(null)).toEqual([])
  }))

it('does not ask while the page is hidden and asks at once when it is back', () =>
  withFakeTime(async pass => {
    try {
      vi.mocked(getAttachmentParsing).mockResolvedValue(inLibrary)
      render(<AttachmentProcessingStatus items={[inLibrary]} />)
      await pass(0)
      look(false)
      await pass(3_600_000)
      expect(calls()).toBe(1)
      look(true)
      await pass(0)
      expect(calls()).toBe(2)
      // Being offline for long ends the asking only until the page is looked at again.
      vi.mocked(getAttachmentParsing).mockReset().mockRejectedValue(new Error('offline'))
      await pass(3_600_000)
      expect(calls()).toBe(11)
      vi.mocked(getAttachmentParsing).mockResolvedValue({ ...complete, savedToLibrary: true })
      look(false)
      look(true)
      await pass(0)
      expect(screen.getByText('Document parsed')).toBeVisible()
    } finally {
      vi.restoreAllMocks()
    }
  }))

it('is silent about a kept file whose text was not recognized', () => {
  const item: AttachmentProcessingItem = {
    attachmentId: 'a',
    filename: 'scan.pdf',
    phase: 'failed',
    detail: 'The parser refused it',
    failureCode: 'limit_exceeded',
    savedToLibrary: true,
  }
  const view = render(<AttachmentProcessingStatus items={[item]} />)
  expect(view.container).toBeEmptyDOMElement()
  view.rerender(<AttachmentProcessingStatus items={[{ ...item, savedToLibrary: undefined }]} />)
  expect(screen.getByText('Too long to recognize')).toBeVisible()
})

it('forgets what it knew once the server has nothing to say about a file any more', () =>
  withFakeTime(async pass => {
    const view = render(<AttachmentProcessingStatus items={[]} />)
    const reading = async () => {
      vi.mocked(getAttachmentParsing).mockResolvedValue(inLibrary)
      view.rerender(<AttachmentProcessingStatus items={loaded()} />)
      await pass(100)
      expect(screen.getByText(RECOGNIZING)).toBeVisible()
    }
    // Another conversation, during which the recognition ends.
    await reading()
    view.rerender(<AttachmentProcessingStatus items={[]} />)
    vi.mocked(getAttachmentParsing).mockResolvedValue({ ...complete, savedToLibrary: true })
    view.rerender(<AttachmentProcessingStatus items={loaded()} />)
    await pass(100)
    expect(screen.queryByRole('status')).toBeNull()

    // The file is deleted while it is followed.
    view.rerender(<AttachmentProcessingStatus items={[]} />)
    await reading()
    vi.mocked(getAttachmentParsing).mockResolvedValue(null)
    await pass(10_000)
    expect(screen.queryByRole('status')).toBeNull()
    view.unmount()

    vi.mocked(getAttachmentParsing).mockResolvedValue(null)
    render(<AttachmentProcessingStatus items={[inLibrary]} />)
    await pass(100)
    expect(screen.queryByRole('status')).toBeNull()
  }))

it('asks again as soon as the connection is back', () =>
  withFakeTime(async pass => {
    vi.mocked(getAttachmentParsing).mockRejectedValue(new Error('offline'))
    render(<AttachmentProcessingStatus items={[inLibrary]} />)
    await pass(3_600_000)
    vi.mocked(getAttachmentParsing).mockResolvedValue({ ...complete, savedToLibrary: true })
    fireEvent(window, new Event('online'))
    await pass(0)
    expect(screen.getByText('Document parsed')).toBeVisible()
  }))
