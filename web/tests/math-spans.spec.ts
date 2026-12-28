// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from 'vitest'
import { mathSpanMatcher } from '@/core/answer/math-spans'
import { normalizeMathMarkup } from '@/core/answer/latex-normalize'
import { normalizeMarkdownForDisplay } from '@/core/answer/markdown-display'
import { labelTokens } from '@/core/answer/presentation/label'
import { normalizePresentationProse } from '@/core/answer/presentation/normalize'
import { expectLinearScaling } from './helpers/linear-scaling'

describe('linear formula scanning', () => {
  const cases = [
    [mathSpanMatcher({ tight: true }), /\$\$[\s\S]*?\$\$|\$(?!\s)(?:\\.|[^\\$\n])*?(?<!\s)\$/g],
    [
      mathSpanMatcher({ tight: true, slashDelimiters: true }),
      /\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)|\$\$[\s\S]*?\$\$|\$(?!\s)(?:\\.|[^\\$\n])*?(?<!\s)\$/g,
    ],
    [
      mathSpanMatcher({
        inline: false,
        escapedDisplay: true,
        escapedDisplayClose: true,
        surroundingNewlines: true,
      }),
      /\n*(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$\n*/g,
    ],
    [mathSpanMatcher({ inline: false, surroundingNewlines: true }), /\n*\$\$[\s\S]*?\$\$\n*/g],
    [
      mathSpanMatcher({ escapedDisplay: true, escapedInline: true }),
      /(?<!\\)\$\$[\s\S]*?\$\$|(?<![\\$])\$(?:\\.|[^\\$\n])+\$/g,
    ],
    [mathSpanMatcher({ display: false }), /\$(?:\\.|[^\\$\n])+\$/g],
  ] as const

  it.each(cases)('preserves delimiter matching and offsets (%#)', (scanner, regex) => {
    let seed = 661
    const alphabet = '$$\\\\a \t\n\r\u2028[]()'
    const sources = ['$$', '$$$', '$a\\$a\\$', '\n\n$$x$$\n\n', '$a\\ $', '$a\r$']
    for (let n = 0; n < 5000; n++) {
      let source = ''
      for (let i = 0; i < 48; i++) {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
        source += alphabet[seed % alphabet.length]
      }
      sources.push(source)
    }
    for (const source of sources) {
      const mark = (span: string, offset: number) => `<${offset}:${span}>`
      expect(source.replace(scanner, mark), JSON.stringify(source)).toBe(
        source.replace(regex, mark)
      )
    }
  })

  it.each([
    ['latex', normalizeMathMarkup],
    ['markdown', normalizeMarkdownForDisplay],
    ['labels', labelTokens],
    ['presentation', normalizePresentationProse],
  ] as const)('%s scales linearly to 25,600 escaped dollars', (_name, normalize) => {
    const build = (n: number) => '$a\\'.repeat(n)
    expect(normalize(build(25_600))).toBeTruthy()
    expectLinearScaling(normalize, build, 25_600)
  })

  it('scales linearly to 102,400 newlines', () => {
    const build = (n: number) => '\n'.repeat(n)
    expect(normalizePresentationProse(build(102_400))).toBe('\n\n')
    expectLinearScaling(normalizePresentationProse, build, 102_400)
  })
})
