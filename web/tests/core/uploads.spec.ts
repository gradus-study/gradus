import { afterEach, beforeEach, expect, it, vi } from 'vitest'

vi.mock('@/core/http/client', () => ({
  apiFetch: vi.fn(async () => new Response(null, { status: 204 })),
  apiUrl: (path: string) => path,
}))

import { apiFetch } from '@/core/http/client'
import { logout } from '@/lib/auth'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import {
  attachmentSourceUrl,
  currentUrl,
  localUrl,
  onUploadStored,
  releaseSentFiles,
  removeUpload,
  retryUpload,
  startUpload,
  uploadState,
} from '@/core/composer/uploads'
import {
  pendingFile,
  pendingPreviewUrl,
  pendingUpload,
  toOutgoingAttachment,
} from '@/core/composer/pending-files'

class FakeRequest {
  static all: FakeRequest[] = []
  upload: { onprogress?: (event: { loaded: number }) => void } = {}
  onload?: () => void
  onerror?: () => void
  onabort?: () => void
  onloadend?: () => void
  status = 0
  response: unknown = null
  url = ''
  sent: File | null = null
  open(_method: string, url: string) {
    this.url = url
    FakeRequest.all.push(this)
  }
  setRequestHeader() {}
  send(file: File) {
    this.sent = file
  }
  abort() {
    this.onabort?.()
    this.onloadend?.()
  }
  answer(status: number, response: unknown) {
    this.status = status
    this.response = response
    this.onload?.()
    this.onloadend?.()
  }
}

const NOW = Date.UTC(2026, 0, 2, 3, 4, 5)
const stored = (id: string, over = {}) => ({
  upload_id: id,
  filename: 'notes.pdf',
  mime_type: 'application/pdf',
  size_bytes: 4,
  expires_at: NOW / 1000 + 3600,
  ...over,
})
const file = (name = 'notes.pdf') => new File(['abcd'], name, { type: 'application/pdf' })
const settled = () => new Promise(resolve => setTimeout(resolve))

const keys: string[] = []
const start = (name?: string) => {
  const key = startUpload(file(name))
  keys.push(key)
  return key
}

beforeEach(() => {
  FakeRequest.all = []
  vi.stubGlobal('XMLHttpRequest', FakeRequest)
  URL.createObjectURL = () => 'blob:local'
  URL.revokeObjectURL = () => undefined
})
afterEach(async () => {
  keys.splice(0).forEach(removeUpload)
  await settled()
  vi.mocked(apiFetch).mockClear()
  vi.unstubAllGlobals()
})

it('reports progress, then names the file by the id and name the server gave', async () => {
  const key = start('scan.png')
  const [request] = FakeRequest.all
  expect(request.url).toBe('/files/uploads?filename=scan.png')
  request.upload.onprogress?.({ loaded: 2 })
  expect(uploadState(key)).toEqual({ state: 'uploading', percent: 50 })
  request.answer(201, stored('u1', { filename: 'scan.png.pdf' }))
  await settled()
  const pending = { type: 'image', filename: 'scan.png', uploadKey: key }
  // Content decides: this picture was a PDF.
  expect(pendingFile(pending)).toEqual({
    type: 'file',
    filename: 'scan.png.pdf',
    mimeType: 'application/pdf',
  })
  expect(toOutgoingAttachment(pending)).toEqual({
    type: 'file',
    filename: 'scan.png.pdf',
    mime_type: 'application/pdf',
    id: 'u1',
    upload: true,
  })
})

it('tells once where a file has arrived, and nothing when it was removed before', async () => {
  signIn('x')
  const told = vi.fn()
  const stop = onUploadStored(told)
  const key = start()
  const removed = start()
  removeUpload(removed)
  const file = stored('u1')
  FakeRequest.all[0].answer(201, file)
  await settled()
  stop()
  start()
  FakeRequest.all[2].answer(201, stored('u3'))
  await settled()
  expect(told).toHaveBeenCalledExactlyOnceWith(
    key,
    {
      type: 'file',
      filename: 'notes.pdf',
      mimeType: 'application/pdf',
      stored: { id: 'u1', expiresAt: file.expires_at },
    },
    'user:x'
  )
})

it('previews an Office file from the server and a PDF from this page', async () => {
  const deck = { type: 'file', filename: 'a.pptx', uploadKey: start('a.pptx') }
  const pdf = { type: 'file', filename: 'b.pdf', uploadKey: start('b.pdf') }
  FakeRequest.all[0].answer(201, stored('u1', { filename: 'a.pptx', mime_type: '' }))
  FakeRequest.all[1].answer(201, stored('u2'))
  await settled()
  expect(pendingPreviewUrl(deck)).toBe('/files/uploads/u1/content')
  expect(pendingPreviewUrl(pdf)).toBe('blob:local')
})

it('sends three at a time and goes on when one is cancelled', async () => {
  const [first] = [start(), start(), start(), start()]
  expect(FakeRequest.all).toHaveLength(3)
  removeUpload(first)
  await settled()
  expect(FakeRequest.all).toHaveLength(4)
  expect(uploadState(first)).toBeUndefined()
})

it('calls anything but a refusal an interruption, and sends again on retry', async () => {
  const key = start()
  FakeRequest.all[0].answer(400, { detail: { error_code: 'upload_invalid', message: 'broken' } })
  await settled()
  expect(uploadState(key)).toMatchObject({ failure: 'interrupted', message: '', retryable: true })
  retryUpload(key)
  FakeRequest.all[1].answer(201, stored('u1'))
  await settled()
  expect(uploadState(key)).toMatchObject({ state: 'stored' })
})

it('shows why the server refused a file and offers no retry for one that is too large', async () => {
  const key = start()
  FakeRequest.all[0].answer(413, { detail: { error_code: 'upload_too_large', message: 'max 80' } })
  await settled()
  expect(uploadState(key)).toMatchObject({
    failure: 'too_large',
    message: 'max 80',
    retryable: false,
  })
})

it('gives up on a connection that moves nothing for a minute', async () => {
  vi.useFakeTimers()
  try {
    const key = start()
    await vi.advanceTimersByTimeAsync(50_000)
    FakeRequest.all[0].upload.onprogress?.({ loaded: 1 })
    await vi.advanceTimersByTimeAsync(50_000)
    expect(uploadState(key)).toMatchObject({ state: 'uploading' })
    await vi.advanceTimersByTimeAsync(10_000)
    expect(uploadState(key)).toMatchObject({ failure: 'interrupted' })
  } finally {
    vi.useRealTimers()
  }
})

it('frees the place of a removed file, also when its answer comes too late', async () => {
  const key = start()
  FakeRequest.all[0].answer(201, stored('u1'))
  await settled()
  removeUpload(key)
  expect(apiFetch).toHaveBeenCalledWith('/files/uploads/u1', { method: 'DELETE' })
})

it('treats an expired file as one to upload again', async () => {
  const key = start()
  FakeRequest.all[0].answer(201, stored('u1', { expires_at: NOW / 1000 - 1 }))
  await settled()
  const upload = { type: 'file', filename: 'notes.pdf' }
  expect(pendingUpload({ ...upload, uploadKey: key })).toMatchObject({
    failure: 'expired',
    retryable: true,
  })
  expect(pendingUpload({ ...upload, stored: { id: 'u2', expiresAt: 1 } })).toMatchObject({
    failure: 'expired',
    retryable: false,
  })
})

class Picture {
  static last: Picture
  onload?: () => void
  src = ''
  constructor() {
    Picture.last = this
  }
}

it('lets go of a file once its message was admitted, and shows it from the server', async () => {
  const revoke = vi.spyOn(URL, 'revokeObjectURL')
  const key = start()
  FakeRequest.all[0].answer(201, stored('sent-pdf'))
  await settled()
  const pending = { type: 'file', filename: 'notes.pdf', uploadKey: key }
  const sent = toOutgoingAttachment(pending)
  releaseSentFiles('s1', [sent])
  const url = '/files/attachments/s1/sent-pdf/notes.pdf'
  expect(revoke).toHaveBeenCalledExactlyOnceWith('blob:local')
  expect(localUrl(key)).toBeUndefined()
  expect(currentUrl('blob:local')).toBe(url)
  expect(pendingPreviewUrl(pending)).toBe(url)
  expect(attachmentSourceUrl(sent)).toBe(url)
  retryUpload(key)
  expect(FakeRequest.all).toHaveLength(1)
})

it('keeps a picture until the browser has the one of the server', async () => {
  vi.stubGlobal('Image', Picture)
  const revoke = vi.spyOn(URL, 'revokeObjectURL')
  revoke.mockClear()
  URL.createObjectURL = () => 'blob:photo'
  const key = start('photo.png')
  FakeRequest.all[0].answer(
    201,
    stored('sent-png', { filename: 'photo.png', mime_type: 'image/png' })
  )
  await settled()
  const sent = toOutgoingAttachment({ type: 'image', filename: 'photo.png', uploadKey: key })
  const shown = () => attachmentSourceUrl(sent, { preferLocal: true })
  releaseSentFiles('s1', [sent])
  const url = '/files/attachments/s1/sent-png/photo.png'
  expect(Picture.last.src).toBe(url)
  // If that never loads, the page keeps showing its own.
  expect(shown()).toBe('blob:photo')
  expect(revoke).not.toHaveBeenCalled()
  Picture.last.onload?.()
  expect(shown()).toBe(url)
  expect(currentUrl('blob:photo')).toBe(url)
  expect(revoke).toHaveBeenCalledExactlyOnceWith('blob:photo')
})

const signIn = (user: string | null) =>
  updateRecoveryPrincipal(user ? { enabled: true, authenticated: true, user_id: user } : null)

it.each([
  ['another account signed in', async () => signIn('y')],
  ['the server says it is signed out', async () => updateRecoveryPrincipal({ enabled: true, authenticated: false })],
  ['it logs out', async () => void (await logout())],
])('stops what is unfinished for an account when %s', async (_how, leave) => {
  signIn('x')
  const all = [start(), start(), start(), start()]
  FakeRequest.all[0].answer(201, stored('u1'))
  await settled()
  expect(FakeRequest.all).toHaveLength(4)
  const queued = start()
  const abort = vi.spyOn(FakeRequest.prototype, 'abort')
  signIn(null)
  await leave()
  signIn('y')
  await settled()
  expect(abort).toHaveBeenCalledTimes(3)
  expect(FakeRequest.all).toHaveLength(4)
  expect(uploadState(queued)).toMatchObject({ failure: 'signed_out' })
  expect(uploadState(all[3])).toMatchObject({ failure: 'signed_out' })
  // Already with the server, under the account that sent it.
  expect(uploadState(all[0])).toMatchObject({ state: 'stored' })
  abort.mockRestore()
})

it('goes on uploading when the same account is confirmed again, and starts nothing before', async () => {
  signIn('x')
  const [first, , , queued] = [start(), start(), start(), start()]
  signIn(null)
  FakeRequest.all[0].answer(201, stored('u1'))
  await settled()
  expect(uploadState(first)).toMatchObject({ state: 'stored' })
  expect(FakeRequest.all).toHaveLength(3)
  signIn('x')
  expect(FakeRequest.all).toHaveLength(4)
  FakeRequest.all[3].answer(201, stored('u4'))
  await settled()
  expect(uploadState(queued)).toMatchObject({ state: 'stored' })
})
