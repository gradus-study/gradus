// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from 'vitest'
import { hasCjk, labelPlainText, labelTokens } from '@/core/answer/presentation/label'
import { nodeText } from '@/core/answer/presentation/types'

describe('directive label inline markup', () => {
  it('turns book-title emphasis into an emphasis token, not literal asterisks', () => {
    expect(labelTokens('S. H. Friedberg, *Linear algebra*, 4th ed., [M]')).toEqual([
      { kind: 'text', value: 'S. H. Friedberg, ' },
      { kind: 'em', children: [{ kind: 'text', value: 'Linear algebra' }] },
      { kind: 'text', value: ', 4th ed., [M]' },
    ])
    expect(labelPlainText('S. H. Friedberg, *Linear algebra*, 4th ed.')).toBe(
      'S. H. Friedberg, Linear algebra, 4th ed.'
    )
  })

  it('reads strong, code and maths, and keeps markers inside code and maths literal', () => {
    expect(labelTokens('**Bold** `x*y*` $a*b*c$ _t_').map(token => token.kind)).toEqual([
      'strong',
      'text',
      'code',
      'text',
      'math',
      'text',
      'em',
    ])
  })

  it.each(['2 * 3 * 4', 'a*b*c', 'snake_case_name', 'p. 3*'])('leaves %s as text', text => {
    expect(labelTokens(text)).toEqual([{ kind: 'text', value: text }])
  })

  it('detects Han text so its emphasis is not slanted', () => {
    expect(hasCjk('线性代数')).toBe(true)
    expect(hasCjk('Linear algebra')).toBe(false)
  })

  it('keeps inline markers when flattening a parsed label', () => {
    expect(
      nodeText({
        type: 'paragraph',
        children: [
          { type: 'text', value: 'A ' },
          { type: 'emphasis', children: [{ type: 'text', value: 'title' }] },
          { type: 'strong', children: [{ type: 'text', value: 'B' }] },
          { type: 'inlineCode', value: 'c' },
          { type: 'inlineMath', value: 'x' },
        ],
      })
    ).toBe('A *title***B**`c`$x$')
  })
})
