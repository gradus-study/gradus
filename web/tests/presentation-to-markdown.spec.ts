// MIT-licensed project file (not derived from DeepTutor sources).
import { expect, it } from 'vitest'
import { presentationToMarkdown } from '@/core/answer/presentation/to-markdown'

it('turns references into a numbered section and cites into [n]', () => {
  const out = presentationToMarkdown(
    [
      'Claim:cite[1,2]{loc="p. 3"} and $a:cite[1]$.',
      '',
      ':::references[参考与引用]',
      '::ref[虚构函数论方法\\[M\\]. 2006: 467.]{n="1"}',
      '::ref[Proakis, \\*Digital Signal Processing\\*, p. 235.]{n="2"}',
      '::ref[Exercise bank.]{kind=exercise_bank}',
      ':::',
    ].join('\n')
  )
  expect(out).toBe(
    [
      'Claim[1, 2, p. 3] and $a:cite[1]$.',
      '',
      '### 参考与引用',
      '',
      '1. 虚构函数论方法[M]. 2006: 467.',
      '2. Proakis, *Digital Signal Processing*, p. 235.',
      '- Exercise bank.',
    ].join('\n')
  )
})

it('leaves maths, code and plain text untouched', () => {
  const text = 'Time 12:30 and $$\n\\tag{1}\nx:y\n$$\n\n```\n:::references[A]\n:::\n```'
  expect(presentationToMarkdown(text)).toBe(text)
})

it('keeps the brackets of a figure caption', () => {
  const saved = (caption: string) => presentationToMarkdown(`::figure[${caption}]{n=1 src="/a.svg"}`)
  expect(saved('Samples $x[n]$ and x\\[0\\]')).toBe('![Samples $x[n]$ and x[0]](/a.svg)')
  // A lone bracket would end the image text early.
  expect(saved('Density on \\[0,1)')).toBe('![Density on \\[0,1)](/a.svg)')
  expect(saved('Sequence $x[n]$ on \\[0,1)')).toBe('![Sequence $x[n]$ on \\[0,1)](/a.svg)')
})

it('keeps the text of other directives', () => {
  const out = presentationToMarkdown(
    [
      '::figure[Four outcomes]{n=1 label="Figure 1" src="/a.svg"}',
      '',
      'See :eqref[Eq. (1)]{n=1} and :future[visible label].',
      '',
      ':::table[Counts]{n=1}',
      '| A | B |',
      '|---|---|',
      '| 1 | $x$ |',
      ':::',
      '',
      '::viz[Diagram ready]{handle="h" status=ready}',
    ].join('\n')
  )
  expect(out).toBe(
    [
      '![Four outcomes](/a.svg)',
      '',
      'See Eq. (1) and visible label.',
      '',
      '**Counts**',
      '',
      '| A | B |',
      '|---|---|',
      '| 1 | $x$ |',
      '',
      'Diagram ready',
    ].join('\n')
  )
  expect(out).not.toMatch(/:::|::|\{n=/)
})

it('keeps the cite locator so the source can be found again', () => {
  expect(presentationToMarkdown('A:cite[2]{loc="p. 235"} B:cite[1,3]{loc="第12页"} C:cite[4]')).toBe(
    'A[2, p. 235] B[1, 3, 第12页] C[4]'
  )
})
