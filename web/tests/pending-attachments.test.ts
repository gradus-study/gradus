// Modified by the Gradus project, 2026.
import assert from 'node:assert/strict'
import test from 'node:test'

import { selectAttachmentFiles } from '../features/chat/controllers/pending-attachments'
import { DEFAULT_ATTACHMENT_LIMITS as limits } from '../lib/attachment-limits'

const MB = 1024 * 1024
const none = { bytes: 0, photos: 0 }

function file(name: string, size: number, type = ''): File {
  return { name, size, type } as File
}

test('library formats up to 200 MB, other files up to 80 MB', () => {
  for (const [name, megabytes, accepted] of [
    ['book.pdf', 200, true],
    ['book.pdf', 201, false],
    ['slides.pptx', 150, true],
    ['photo.avif', 80, true],
    ['photo.avif', 81, false],
  ] as const) {
    const result = selectAttachmentFiles([file(name, megabytes * MB, name.endsWith('avif') ? 'image/avif' : '')], none, limits)
    assert.deepEqual(result.rejected, accepted ? [] : [{ name, reason: 'too_large' }])
    assert.equal(result.accepted.length, accepted ? 1 : 0)
  }
})

test('the new files of one message are at most 200 MB together', () => {
  const files = [file('a.pdf', 100 * MB), file('b.pdf', 60 * MB), file('c.txt', 40 * MB)]
  const result = selectAttachmentFiles(files, { bytes: 50 * MB, photos: 0 }, limits)
  assert.deepEqual(
    result.accepted.map(({ name }) => name),
    ['a.pdf', 'c.txt']
  )
  assert.deepEqual(result.rejected, [{ name: 'b.pdf', reason: 'quota' }])
})

test('at most nine photos, counting those already chosen', () => {
  const photos = Array.from({ length: 3 }, (_, i) => file(`${i}.jpg`, MB, 'image/jpeg'))
  const result = selectAttachmentFiles(photos, { bytes: 0, photos: 8 }, limits)
  assert.equal(result.accepted.length, 1)
  assert.deepEqual(result.rejected, [
    { name: '1.jpg', reason: 'too_many_photos' },
    { name: '2.jpg', reason: 'too_many_photos' },
  ])
})

test('unknown and empty files are left out', () => {
  const files = [file('tool.exe', 1, 'application/x-msdownload'), file('empty.txt', 0)]
  assert.deepEqual(selectAttachmentFiles(files, none, limits).rejected, [
    { name: 'tool.exe', reason: 'unsupported' },
    { name: 'empty.txt', reason: 'empty' },
  ])
})
