import { act, renderHook, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { beforeEach, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ exists: vi.fn(), upload: vi.fn() }))
vi.mock('@/features/chat/api/file-uploads', async importOriginal => ({
  ...(await importOriginal<typeof import('@/features/chat/api/file-uploads')>()),
  uploadExists: api.exists,
  uploadFile: api.upload,
}))

import {
  type PendingAttachment,
  toDraftAttachment,
} from '@/features/chat/controllers/pending-attachments'
import { useAttachmentIntake } from '@/features/chat/controllers/useAttachmentIntake'
import { DEFAULT_ATTACHMENT_LIMITS } from '@/lib/attachment-limits'

const showError = vi.fn()
const t = ((key: string, values: Record<string, string>) =>
  key.replace(/\{\{(\w+)\}\}/g, (_, name: string) => values[name])) as never

function mount() {
  return renderHook(() => {
    const [attachments, setAttachments] = useState<PendingAttachment[]>([])
    const intake = useAttachmentIntake({
      attachments,
      setAttachments,
      limits: DEFAULT_ATTACHMENT_LIMITS,
      showError,
      t,
    })
    return { attachments, ...intake }
  })
}

beforeEach(() => {
  showError.mockClear()
  api.exists.mockReset().mockResolvedValue(true)
  api.upload.mockReset().mockReturnValue(new Promise(() => {}))
  URL.createObjectURL = () => 'blob:local'
})

const later = Date.now() / 1000 + 3600

it('keeps what is still there and names only what is gone', async () => {
  api.exists.mockImplementation(async (id: string) => id !== 'gone')
  const { result } = mount()
  await act(() =>
    result.current.restore([
      { type: 'file', filename: 'kept.pdf', stored: { id: 'kept', expiresAt: later } },
      { type: 'file', filename: 'gone.pdf', stored: { id: 'gone', expiresAt: later } },
      { type: 'file', filename: 'half.pdf', uploadKey: 'of-another-page' },
      { type: 'quote', filename: 'quote.md', text: 'a passage' },
      { type: 'file', filename: 'old.pdf', sent: { id: 's', url: '/files/attachments/c/s/old.pdf' } },
    ])
  )
  expect(result.current.attachments.map(item => item.filename)).toEqual([
    'kept.pdf',
    'quote.md',
    'old.pdf',
  ])
  expect(showError).toHaveBeenCalledExactlyOnceWith(
    'These files were not kept. Please add them again: half.pdf, gone.pdf'
  )
})

it('uploads the files that a draft of an older page still holds', async () => {
  const { result } = mount()
  await act(() =>
    result.current.restore([
      { filename: 'notes.txt', mimeType: 'text/plain', base64: btoa('hello') },
      { filename: 'quote.md', mimeType: 'text/markdown', base64: btoa('a passage') },
      { filename: 'broken.pdf', base64: '%%%' },
    ])
  )
  await waitFor(() => expect(api.upload).toHaveBeenCalledOnce())
  expect(await (api.upload.mock.calls[0][0] as File).text()).toBe('hello')
  expect(result.current.attachments.map(item => item.type).sort()).toEqual(['file', 'quote'])
  expect(showError).toHaveBeenCalledExactlyOnceWith(expect.stringContaining('broken.pdf'))
})

it('finds an upload again that went on while another conversation was open', async () => {
  let finish!: (file: unknown) => void
  api.upload.mockReturnValue(new Promise(resolve => (finish = resolve)))
  const first = mount()
  await act(() => first.result.current.addFiles([new File(['x'], 'a.pdf')]))
  const draft = first.result.current.attachments.map(toDraftAttachment)
  first.unmount()
  await act(async () =>
    finish({ upload_id: 'u1', filename: 'a.pdf', mime_type: 'application/pdf', expires_at: later })
  )
  const second = mount()
  await act(() => second.result.current.restore(draft))
  expect(second.result.current.attachments.map(toDraftAttachment)).toMatchObject([
    { filename: 'a.pdf', stored: { id: 'u1' } },
  ])
  expect(showError).not.toHaveBeenCalled()
})
