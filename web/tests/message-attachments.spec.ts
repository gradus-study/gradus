import { expect, it } from 'vitest'

import {
  filesOfOtherMessages,
  filesTakenBy,
  messageFiles,
  wireAttachments,
} from '@/features/chat/model/attachments'

const uploaded = { type: 'file', filename: 'a b.pdf', id: 'u1', upload: true }

it('names a new file by its upload and one the conversation has by its id', () => {
  expect(wireAttachments([uploaded], new Set())).toEqual([{ type: 'upload', upload_id: 'u1' }])
  expect(wireAttachments([uploaded], new Set(['u1']))).toEqual([{ type: 'sent', id: 'u1' }])
  expect(
    wireAttachments(messageFiles([{ type: 'file', url: '/files/attachments/s1/a1/x.pdf' }]), new Set())
  ).toEqual([{ type: 'sent', id: 'a1' }])
})

it('sends a quote as text, also one that an older page has encoded', () => {
  const old = { type: 'quote', filename: 'quote.md', base64: btoa('limit') }
  expect(wireAttachments(messageFiles([old]), new Set())).toEqual([{ type: 'quote', text: 'limit' }])
})

it('keeps a file as an upload while its own message is edited', () => {
  const [taken] = filesTakenBy('s1', [uploaded])
  expect(taken.url).toBe('/files/attachments/s1/u1/a%20b.pdf')
  const messages = [
    { id: 1, attachments: [taken] },
    { id: 3, attachments: [{ ...uploaded, id: 'u3' }] },
  ]
  expect(filesOfOtherMessages(messages, [])).toEqual(new Set(['u1']))
  expect(filesOfOtherMessages(messages, [1])).toEqual(new Set())
})
