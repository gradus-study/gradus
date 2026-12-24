// MIT-licensed project file (not derived from DeepTutor sources).
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { normalizePresentationProse } from '@/lib/presentation/normalize'
import { parsePresentation } from '@/lib/presentation/parse'
import { protectedSpans } from '@/lib/presentation/protected-spans'
import { directiveRegistry, remarkPresentation } from '@/lib/presentation/registry'
import {
  isPlainPresentationText,
  presentationMode,
  type PresentationNode,
} from '@/lib/presentation/types'

describe('presentation normalization', () => {
  it('uses collision-free private-use tokens even past a single index digit', () => {
    const source = '\uE000\uE010\uE001'
    const { mask, restore } = protectedSpans(source)
    const originals = Array.from({ length: 20 }, (_, i) => `:future[${i} $&]`)
    const tokens = originals.map(mask)
    expect(tokens.every(token => /^[\uE000-\uF8FF]+$/.test(token))).toBe(true)
    expect(new Set(tokens).size).toBe(originals.length)
    expect(tokens.every(token => !source.includes(token))).toBe(true)
    expect(restore(source + tokens.join('\n'))).toBe(source + originals.join('\n'))
  })

  it('restores every copy of nested masks in reverse registration order', () => {
    const { mask, restore } = protectedSpans('')
    const inner = mask('`x` $&')
    const outer = mask(`\\text{${inner}}`)
    expect(restore(`${outer}\n${inner}\n${outer}`)).toBe('\\text{`x` $&}\n`x` $&\n\\text{`x` $&}')
  })

  it.each([
    'presentation-citations.spec.ts',
    'ordinary-markdown-corpus.spec.tsx',
    'presentation-context.spec.tsx',
    'presentation-math.spec.ts',
    'presentation-normalize.spec.ts',
    'presentation-parse.spec.ts',
    'presentation-renderer.spec.tsx',
  ])('retains the MIT license header in %s', filename => {
    expect(readFileSync(`${process.cwd()}/tests/${filename}`, 'utf8')).toMatch(
      /^\/\/ MIT-licensed project file \(not derived from DeepTutor sources\)\.\n/
    )
  })

  const examples = [
    ['A | B\n--- | --- | ---\n$x|y$ | z', 'A | B\n|---|---|\n$x\\vert y$ | z'],
    ['A | B\n---\nx | y', 'A | B\n|---|---|\nx | y'],
    ['结果$x$，成立。', '结果$x$，成立。'],
    ['\\(x+y\\)', '$x+y$'],
    ['\\[x\\]', '\\[x\\]'],
    ['\\[x=1\\]', '\n\n$$\nx=1\n$$\n\n'],
    ['$$x+y$$', '\n\n$$\nx+y\n$$\n\n'],
    ['#Title', '# Title'],
    ['| a | b |\n|---|\n| $x|y$ | z |', '| a | b |\n|---|---|\n| $x\\vert y$ | z |'],
    ['$x，y$', '$x,y$'],
    ['$ATP，PPi$', '$ATP,PPi$'],
    ['$\\text{甲，乙}$', '$\\text{甲，乙}$'],
    ['| $\\text{a|b}$ | 1 |', '| $\\text{a\\textbar b}$ | 1 |'],
    ['| $\\text{a{b|c}}$ | 1 |', '| $\\text{a{b\\textbar c}}$ | 1 |'],
    ['| $|x|$ | 1 |', '| $\\vert x\\vert$ | 1 |'],
    ['| $|1|$ | 1 |', '| $\\vert1\\vert$ | 1 |'],
    ['| $x| y$ | 1 |', '| $x\\vert y$ | 1 |'],
    ['| $x|  $ | 1 |', '| $x\\vert  $ | 1 |'],
    ['| $\\text{a|1}$ | 1 |', '| $\\text{a\\textbar1}$ | 1 |'],
    ['| $\\text{a| b}$ | 1 |', '| $\\text{a\\textbar b}$ | 1 |'],
    ['| $\\text{a|  }$ | 1 |', '| $\\text{a\\textbar  }$ | 1 |'],
    ['| $x|y\\ $ | 1 |', '| $x\\vert y\\ $ | 1 |'],
    ['| $\\text{a|b}\\ $ | 1 |', '| $\\text{a\\textbar b}\\ $ | 1 |'],
    ['a  \n\n\nb \t', 'a\n\nb'],
    [
      "```python\nx = '$a，b$'  \n\n\n#literal\n```",
      "```python\nx = '$a，b$'  \n\n\n#literal\n```",
    ],
    ['~~~text\n\\(x\\)\n~~~', '~~~text\n\\(x\\)\n~~~'],
    ['`$x，y$` and ``\\(x\\)``', '`$x，y$` and ``\\(x\\)``'],
  ]
  it.each(examples)('repairs %j without changing meaning', (input, expected) => {
    expect(normalizePresentationProse(input)).toBe(expected)
  })
  it.each(examples)('is idempotent for %j', input => {
    const once = normalizePresentationProse(input)
    expect(normalizePresentationProse(once)).toBe(once)
  })
  it('preserves every unfinished code-fence prefix', () => {
    const code = '```text\n$x，y$\n\n\n#title  \n```'
    for (let i = 3; i <= code.length; i++) {
      expect(normalizePresentationProse(code.slice(0, i))).toBe(code.slice(0, i))
    }
  })
})

describe('directive registry', () => {
  it('uses generic fallback for an unclosed container, including a streamed prefix', () => {
    for (const streaming of [false, true]) {
      const source = ':::table[Counts]\nBody'
      const node: PresentationNode = {
        type: 'containerDirective',
        name: 'table',
        attributes: {},
        children: [],
        position: { start: { offset: 0, line: 1 }, end: { offset: source.length, line: 2 } },
      }
      remarkPresentation({ scope: 'turn', streaming })(node, {
        value: source,
      })
      expect((node.data?.hProperties as Record<string, string>)['data-presentation']).toBe(
        'unknown'
      )
    }
  })
  it('keeps plain paragraphs synchronous and conservatively delegates all markup', () => {
    expect(isPlainPresentationText('An outcome is one possible result.')).toBe(true)
    expect(isPlainPresentationText('结果成立。')).toBe(true)
    for (const content of [
      ':cite[1]',
      '#Title',
      '$x$',
      '\\(x\\)',
      '`x`',
      '1. Item',
      '- Item',
      '+ Item',
      'a\nb',
      '&amp;',
      'synthetic@example.invalid',
      'www.example.invalid',
      ':::future',
    ]) {
      expect(isPlainPresentationText(content), content).toBe(false)
    }
  })
  const examples: [string, string, Record<string, string>, string][] = [
    ['cite', 'textDirective', { loc: 'p. 3' }, '1,2,3,4'],
    ['references', 'containerDirective', {}, 'References'],
    ['ref', 'leafDirective', { n: '1' }, 'Synthetic source'],
    ['ref', 'leafDirective', { kind: 'exercise_bank' }, 'Synthetic bank'],
    ['figure', 'leafDirective', { n: '1', label: 'Figure 1', src: '/synthetic.svg' }, 'A figure'],
    ['table', 'containerDirective', {}, 'A table'],
    ['eqref', 'textDirective', { n: '2' }, 'Eq. (2)'],
    ['eqref', 'textDirective', {}, 'Above'],
    ['exercise', 'textDirective', { id: 'synthetic-1' }, 'Exercise 1'],
    ['viz', 'leafDirective', { handle: 'synthetic', status: 'pending' }, 'A visualization'],
    ['viz', 'leafDirective', { handle: 'synthetic', status: 'ready' }, 'A visualization'],
    ['viz', 'leafDirective', { handle: 'synthetic', status: 'failed' }, 'A visualization'],
    ['code', 'containerDirective', {}, 'A program'],
  ]
  it.each(examples)('registers %s (%s)', (name, type, attributes, label) => {
    expect(directiveRegistry[name].type).toBe(type)
    expect(directiveRegistry[name].valid(attributes, label)).toBe(true)
    const node: PresentationNode = {
      type,
      name,
      attributes,
      children:
        type === 'containerDirective'
          ? [
              {
                type: 'paragraph',
                data: { directiveLabel: true },
                children: [{ type: 'text', value: label }],
              },
            ]
          : [{ type: 'text', value: label }],
    }
    remarkPresentation({ scope: 'turn' })(node)
    expect((node.data?.hProperties as Record<string, string>)['data-presentation']).toBe(name)
  })
  it.each([
    ['cite', {}, '1,no'],
    ['ref', {}, 'Source'],
    ['ref', { kind: 'exercise_bank', n: '1' }, 'Bank'],
    ['figure', { n: '1', src: '/x' }, 'Image'],
    ['exercise', {}, 'Exercise'],
    ['viz', { handle: 'v', status: 'other' }, 'Visualization'],
  ] as [string, Record<string, string>, string][])(
    'rejects missing/invalid %s attributes',
    (name, attributes, label) => {
      expect(directiveRegistry[name].valid(attributes, label)).toBe(false)
    }
  )
  it.each([
    ':future[Label]',
    '::future[Label]',
    ':::future[Title]\nBody\n:::',
    '> :::future[Title]\n> Body\n> :::',
  ])('preserves unknown directive source through the real parser: %s', source => {
    const tree = parsePresentation(source)
    remarkPresentation({ scope: 'turn' })(tree, { value: source })
    function visit(node: PresentationNode) {
      if (node.type.endsWith('Directive')) {
        expect(node.data?.hProperties).toMatchObject({
          'data-presentation': 'literal',
          'data-source': source.replace(/(^|\n)> /g, '$1'),
        })
        expect(node.children).toEqual([])
      }
      node.children?.forEach(visit)
    }
    visit(tree)
  })
  it.each([false, true])('uses a fixed heading map while streaming=%s', streaming => {
    const tree = {
      type: 'root',
      children: [1, 2, 3, 4, 5, 6].map(depth => ({ type: 'heading', depth })),
    }
    remarkPresentation({ scope: 'turn', streaming })(tree)
    expect(tree.children.map(node => node.depth)).toEqual([3, 4, 4, 4, 4, 4])
  })
  it('selects presentation only for the actual TM capability', () => {
    expect(presentationMode('tm_mastery')).toBe('tm.presentation.v2')
    expect(presentationMode('chat')).toBeUndefined()
    expect(presentationMode('mastery_path')).toBeUndefined()
  })
})
