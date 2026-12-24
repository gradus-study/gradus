// MIT-licensed project file (not derived from DeepTutor sources).
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  hasAttachableFile,
  prepareAttachmentFiles,
} from '../features/chat/controllers/pending-attachments'
import { photoUploadSize } from '../lib/photo-upload'

test('ordinary photos and screenshots are sent untouched', () => {
  for (const [width, height] of [
    [800, 600],
    [4032, 3024],
    [5712, 4284],
  ]) {
    assert.equal(photoUploadSize(width, height, true), null)
  }
})

test('a very large photo is sent with a 3200 pixel long side', () => {
  assert.deepEqual(photoUploadSize(16320, 12240, true), { width: 3200, height: 2400 })
  assert.deepEqual(photoUploadSize(6120, 8160, true), { width: 2400, height: 3200 })
})

test('a format the server cannot open is converted but never enlarged', () => {
  assert.deepEqual(photoUploadSize(4032, 3024, false), { width: 3200, height: 2400 })
  assert.deepEqual(photoUploadSize(1000, 750, false), { width: 1000, height: 750 })
})

test('a long screenshot keeps its width as far as a phone canvas allows', () => {
  assert.equal(photoUploadSize(1440, 18000, true), null)
  const size = photoUploadSize(3000, 12000, true)
  assert.deepEqual(size, { width: 1600, height: 6400 })
  const long = photoUploadSize(4000, 40000, true)
  assert.ok(long && long.width * long.height <= 16_777_216 && long.width > 1200)
})

test('files are passed on in order, except photos that nobody can open', async () => {
  // Node has no canvas, like a browser that cannot decode HEIC.
  const files = [
    new File(['a'], 'photo.jpg', { type: 'image/jpeg' }),
    new File(['b'], 'notes.txt', { type: 'text/plain' }),
    new File(['<svg/>'], 'figure.svg', { type: 'image/svg+xml' }),
  ]
  const heic = new File(['a'], 'IMG_1.HEIC', { type: 'image/heic' })
  const { prepared, unreadable } = await prepareAttachmentFiles([heic, ...files])
  assert.deepEqual(unreadable, [{ name: 'IMG_1.HEIC', reason: 'unreadable_photo' }])
  assert.equal(prepared.length, 3)
  prepared.forEach((file, index) => assert.equal(file, files[index]))
})

test('a pasted HEIC without a type still counts as an attachment', () => {
  assert.equal(hasAttachableFile([new File(['a'], 'IMG_1.HEIC')]), true)
  assert.equal(hasAttachableFile([new File(['a'], 'run.exe')]), false)
  assert.equal(hasAttachableFile([]), false)
})
