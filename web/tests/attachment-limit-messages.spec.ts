import { createInstance } from 'i18next'
import { expect, it } from 'vitest'

import {
  type AttachmentRejectionReason,
  attachmentRejectionMessage,
} from '@/features/chat/controllers/pending-attachments'
import en from '@/locales/en/app.json'
import zh from '@/locales/zh/app.json'
import ja from '@/locales/ja/app.json'

const limits = { maxFileBytes: 64 * 1024 * 1024 }

it.each(['en', 'zh', 'ja'])('names every file, its limit and what to do in %s', async lng => {
  const i18n = createInstance()
  await i18n.init({
    lng,
    keySeparator: false,
    nsSeparator: false,
    resources: { en: { translation: en }, zh: { translation: zh }, ja: { translation: ja } },
  })
  const message = (...items: [string, AttachmentRejectionReason][]) =>
    attachmentRejectionMessage(
      items.map(([name, reason]) => ({ name, reason })),
      limits,
      i18n.t
    )
  const tooLarge = message(['a.pdf', 'too_large'], ['b.pdf', 'too_large'], ['c.bin', 'too_large'])
  expect(tooLarge).toMatch(/a\.pdf, b\.pdf.*200 MB.*c\.bin.*64 MB/)
  expect(message(['a.pdf', 'quota'])).toMatch(/200 MB.*a\.pdf/)
  expect(message(['a.jpg', 'too_many_photos'])).toMatch(/9.*a\.jpg/)
  expect(tooLarge).not.toContain('{{')
})
