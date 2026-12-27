// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from 'vitest'
import {
  equationNumbers,
  IncrementalPresentationPreparer,
  parsePresentation,
  preparePresentation,
} from '@/core/answer/presentation/parse'
import { PRESENTATION_DEMO } from '@/lib/presentation/demo'
import { nodeText, type PresentationNode } from '@/core/answer/presentation/types'
import { INLINE_CODE_DIRECTIVE_CASE, TABLE_PIPE_CASES } from './presentation-review-cases'
import { renderPresentationMath } from '@/core/answer/presentation/math'

function nodes(tree: PresentationNode, type: string): PresentationNode[] {
  return [
    ...(tree.type === type ? [tree] : []),
    ...(tree.children?.flatMap(child => nodes(child, type)) ?? []),
  ]
}

describe('strict presentation parser and protected normalization', () => {
  it.each([
    ['code fence', '开头，重点内容\n\n```python\n中文**，代码**\n\nmore code，content\n```\n\n结尾，说明'],
    ['display math', '开头，说明\n\n$$\nx = a，b\n\n c = d\n$$\n\n结尾，说明'],
    ['Chinese emphasis', '前文，普通内容\n\n中文**重点，内容**继续说明'],
    ['late Chinese emphasis closer', '前文，说明\n\n中文**暂时未闭合\n\n稍后出现**继续。\n\n结束。'],
    ['list', '介绍，说明\n\n- 中文，项目一\n- English，项目二\n\n结尾，说明'],
  ])('prepares incremental %s exactly like one shot at every chunk', (_name, input) => {
    const preparer = new IncrementalPresentationPreparer()
    for (let length = 0; length <= input.length; length++) {
      const prefix = input.slice(0, length)
      const actual = preparer.prepare(prefix, 'zh', true)
      const expected = preparePresentation(prefix, 'zh', true)
      expect(actual, `prefix length ${length}`).toBe(expected)
    }
    expect(preparer.prepare(input, 'zh', false)).toBe(preparePresentation(input, 'zh', false))
  })

  it('repairs CJK prose inside containers while preserving directive and literal source', () => {
    const literal = '中文**，重点**内容'
    const opaque = [
      `::figure[${literal}]{n=1 label="${literal}" src="/synthetic.svg"}`,
      `:cite[1]{loc="${literal}"}`,
      `:future[${literal}]`,
      `\`${literal}\``,
      `~~~text\n${literal}\n~~~`,
      `$$\n\\text{${literal}}\n$$`,
      `$\\text{${literal}}$`,
      `:cite[1]{loc="${literal}`,
    ]
    for (const source of opaque) {
      const input = `:::table[Example]\n${literal}\n\n${source}\n:::`
      const output = preparePresentation(input, 'zh')
      expect(output).toContain('中文 **，重点** 内容')
      expect(output).toContain(source)
      expect(preparePresentation(output, 'zh')).toBe(output)
    }
  })

  it.each([
    '| A | B |\n|---|---|\n| $x\\ $ | 1 |',
    '| A | B |\n|---|---|\n| $x\\ $ | $y$ |',
  ])('preserves TeX control spaces and table columns across repeated preparation: %s', input => {
    const once = preparePresentation(input)
    expect(once).toBe(input)
    expect(preparePresentation(once)).toBe(once)
    const tree = parsePresentation(once)
    expect(nodes(tree, 'tableRow').map(row => row.children?.length)).toEqual([2, 2])
    const formulas = nodes(tree, 'inlineMath').map(node => node.value)
    expect(formulas).toEqual(input.includes('$y$') ? ['x\\ ', 'y'] : ['x\\ '])
    for (const formula of formulas) {
      expect(renderPresentationMath(formula!)).toContain('katex')
    }
  })

  it('ignores incomplete directive syntax inside inline code', () => {
    for (const prefix of ['', ':cite[2]\n\n']) {
      const output = preparePresentation(prefix + INLINE_CODE_DIRECTIVE_CASE)
      expect(output).toContain('`:cite[1`')
      expect(output).toContain('$x+y$')
      expect(output).toContain('$a,b$')
    }
  })

  it('stops directive protection before a half-open math interval', () => {
    const input = String.raw`结果:cite[1] 在半开区间 $[0, 1)$ 上满足 \(x + y\) 且 $a，b$。`
    const output = preparePresentation(input)
    expect(output).toContain(':cite[1]')
    expect(output).toContain('$x + y$')
    expect(output).toContain('$a,b$')
    expect(preparePresentation(`${input} [2]`)).not.toContain('"citation"')
  })

  it('protects a streamed directive after a right-closed math interval', () => {
    const input = '结果:cite[1] 在 $(a, b]$ 中 :cite[2,3'
    const output = preparePresentation(input)
    expect(output).toContain(':cite[2,3')
    expect(output).not.toContain('"citation"')
    expect(preparePresentation(`${input} $a，b$ [2]`)).toContain(':cite[2,3 $a，b$ [2]')
  })

  it('preserves aligned row spacing before later bracket delimiters', () => {
    const input = String.raw`$$
\begin{aligned}
a &= b \\[6pt]
c &= d
\end{aligned}
$$

以及 \[x=1\]`
    const output = preparePresentation(input)
    expect(nodes(parsePresentation(output), 'math').map(node => node.value)).toEqual([
      String.raw`\begin{aligned}
a &= b \\[6pt]
c &= d
\end{aligned}`,
      'x=1',
    ])
    expect(preparePresentation(output)).toBe(output)
    const escapedClosing = input.replace(String.raw`\[x=1\]`, String.raw`转义 \]`)
    expect(nodes(parsePresentation(preparePresentation(escapedClosing)), 'math')).toHaveLength(1)
    expect(preparePresentation(escapedClosing)).toContain(String.raw`转义 \]`)
  })

  it('keeps escaped reference brackets out of display math', () => {
    const input = String.raw`参考 \[1\] 的结论。`
    expect(preparePresentation(input)).toBe(input)
    expect(nodes(parsePresentation(preparePresentation(input)), 'math')).toEqual([])
  })

  it.each([
    [String.raw`区间 $\lbrack0,1)$ 与 $(0,a\rbrack$ 上`, ['区间 ', String.raw`\lbrack0,1)`, ' 与 ', String.raw`(0,a\rbrack`, ' 上']],
    [String.raw`序列 $x[n]$，采样 x\[0\]`, ['序列 ', 'x[n]', '，采样 x[0]']],
    [String.raw`比值 A\:B，北京\:科学，12\:30`, ['比值 A:B，北京:科学，12:30']],
  ])('reads the whole caption of a book figure: %s', (label, expected) => {
    const input = `前文。\n\n::figure[${label}]{n="1" label="图 1" src="/api/a" source="1" note="（资料来源：文献[1]）"}\n\n后文。`
    const tree = parsePresentation(preparePresentation(input, 'zh'))
    expect(tree.children?.map(node => node.type)).toEqual(['paragraph', 'leafDirective', 'paragraph'])
    const figure = tree.children![1]
    expect(figure.attributes).toMatchObject({ n: '1', label: '图 1', src: '/api/a', source: '1' })
    expect(figure.children?.map(node => node.value)).toEqual(expected)
    for (const formula of nodes(figure, 'inlineMath')) {
      const html = renderPresentationMath(formula.value!)
      expect(html).toContain('katex')
      expect(html).not.toContain('katex-error')
    }
  })

  it('shows the web address of a reference as it is', () => {
    const urls = ['https://doi.org/10.1000/a:b', 'http://a.test:80/x', 'https://a.test/b_c', 'https://zh.a.test/File:X_y']
    for (const url of urls) {
      const tree = parsePresentation(preparePresentation(`::ref[张三. 北京\\:科学, 2024. ${url}]{n="1"}`, 'zh'))
      expect(nodeText(tree.children![0])).toBe(`张三. 北京:科学, 2024. ${url}`)
      expect(nodes(tree, 'link').map(node => nodeText(node))).toEqual([url])
    }
  })

  it('is idempotent for the complete fixture', () => {
    const once = preparePresentation(PRESENTATION_DEMO)
    expect(preparePresentation(once)).toBe(once)
  })

  it.each([
    ...TABLE_PIPE_CASES,
    'A | B\n---|---\n$|x|$ | 1',
    String.raw`| A | B |
|---|---|
| \(|x|\) | 1 |`,
  ])('normalizes table pipes without trailing math spaces and is idempotent: %s', input => {
    for (const prefix of ['', ':cite[2]\n\n']) {
      const once = preparePresentation(prefix + input)
      expect(once).toContain(String.raw`\vert`)
      for (const [math] of once.matchAll(/\$(?:\\.|[^\\$\n])+\$/g))
        expect(math).not.toMatch(/[ \t]+\$$/)
      expect(preparePresentation(once)).toBe(once)
    }
  })

  it('restores nested code masks inside display math', () => {
    const input = '$$\\text{`x`}$$'
    const output = preparePresentation(input)
    expect(output).toBe('\n\n$$\n\\text{`x`}\n$$\n\n')
    expect(output).not.toMatch(/[\uE000-\uF8FF]/)
    expect(preparePresentation(output)).toBe(output)
  })

  it('leaves TOC syntax and its heading citation intact without expanding the TOC', () => {
    const input = '[TOC]\n\n# 标题 :cite[1]\n\n正文'
    expect(preparePresentation(input)).toBe(input)
  })

  it('parses math adjacent to Chinese prose', () => {
    const tree = parsePresentation(preparePresentation('结果$x$，成立；$y$。'))
    expect(nodes(tree, 'inlineMath').map(node => node.value)).toEqual(['x', 'y'])
  })

  it('normalizes table bodies but preserves their metadata and code bodies', () => {
    const input =
      ':::table[Title $a，b$]{note="[1, p. 3]"}\n| A | B |\n|---|\n| $x|y$ | z |\n:::\n\n```text\n\\(x\\) :cite[1]\n```'
    const prepared = preparePresentation(input)
    expect(prepared).toContain(':::table[Title $a，b$]{note="[1, p. 3]"}')
    expect(prepared).toContain('|---|---|\n| $x\\vert y$ | z |')
    expect(prepared).toContain('```text\n\\(x\\) :cite[1]\n```')
  })

  it('leaves directive labels and legacy citation syntax unchanged', () => {
    const input = ':exercise[Try [1, p. 3]]{id="synthetic"} and [1].'
    expect(preparePresentation(input)).toBe(input)
  })

  it('preserves incomplete directive prefixes', () => {
    const directive =
      '::figure[Title $x，y$ [1]]{n=1 label="Figure 1" src="/synthetic.svg" note="[1, p. 3]"}'
    for (let length = 9; length <= directive.length; length++) {
      const prefix = directive.slice(0, length)
      const once = preparePresentation(prefix)
      expect(once, prefix).toBe(prefix)
      expect(preparePresentation(once), prefix).toBe(once)
    }
  })

  it('accepts every streamed prefix without throwing or leaking protection tokens', () => {
    const input =
      ':cite[1]{loc="p. 3"}\n\n:::table[Counts]\n| A | B |\n|---|---|\n| $x$ | 2 |\n:::\n\n```python\nprint(\':future[x]\')\n```'
    for (let length = 0; length <= input.length; length++) {
      const once = preparePresentation(input.slice(0, length))
      expect(once).not.toMatch(/[\uE000-\uF8FF]/)
      expect(preparePresentation(once)).toBe(once)
    }
  })

  it('does not consume literal protection-marker-like text', () => {
    const input = '\uE000\uE010\uE001\n\n`literal`\n\n\uE000\uE000\uE011\uE001'
    expect(preparePresentation(input)).toBe(input)
  })

  it('finds forward equation targets only in display math, never literal code', () => {
    const input =
      ':eqref[Eq. (2)]{n=2}\n\n$$\nx=2\\tag{2}\n$$\n\n```text\n$$x\\tag{9}$$\n```\n\n$z\\tag{8}$'
    expect([...equationNumbers(input)]).toEqual(['2'])
  })
})
