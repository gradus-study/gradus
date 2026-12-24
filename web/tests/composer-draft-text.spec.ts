import { expect, it } from 'vitest'

import { mergeDraftText } from '@/lib/editor/composerDraft'

it.each([
  ['the same words are not repeated', 'AAA', 'AAA', 'AAA'],
  ['the newer copy wins', 'AAA', 'AAAb', 'AAAb'],
  ['an older copy adds nothing', 'moved\n\nAAA', 'AAA', 'moved\n\nAAA'],
  ['different words are both kept', 'stored', 'typed', 'stored\ntyped'],
  ['words that also occur inside the draft are new', '为什么取共轭？从定义开始', '从定义开始', '为什么取共轭？从定义开始\n从定义开始'],
  ['a draft that occurs inside what is typed is kept', '好', '你好', '好\n你好'],
  ['the last line written once more is new', 'a\nb', 'b', 'a\nb\nb'],
  ['nothing typed', 'stored', '', 'stored'],
  ['nothing stored', undefined, 'typed', 'typed'],
])('%s', (_case, stored, current, merged) => {
  expect(mergeDraftText(stored, current)).toBe(merged)
})
