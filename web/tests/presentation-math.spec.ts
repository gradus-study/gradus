// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from 'vitest'
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import remarkMath from 'remark-math'
import { renderPresentationMath } from '@/core/answer/presentation/math'
import { normalizePresentationProse } from '@/core/answer/presentation/normalize'

describe('presentation math', () => {
  it.each([
    ['结果$x$，成立。', 'x'],
    ['全角标点：$a，b$。', 'a,b'],
    ['\\(x\\)', 'x'],
  ])('parses inline math in %s using real remark-math', (content, formula) => {
    const tree = unified()
      .use(remarkParse)
      .use(remarkMath)
      .parse(normalizePresentationProse(content))
    const paragraph = tree.children[0]
    expect(paragraph.type).toBe('paragraph')
    if (paragraph.type === 'paragraph') {
      expect(
        paragraph.children.filter(node => node.type === 'inlineMath').map(node => node.value)
      ).toEqual([formula])
    }
  })

  it.each([
    String.raw`\ce{H2SO4}`,
    String.raw`\ce{2H2 + O2 -> 2H2O}`,
    String.raw`\begin{aligned}a&=1\\b&=2\end{aligned}\tag{1}`,
    String.raw`\begin{cases}1 & x>0\\0 & x=0\end{cases}`,
    String.raw`\begin{pmatrix}1&0\\0&1\end{pmatrix}`,
  ])('renders the supported KaTeX environment %s', formula => {
    const html = renderPresentationMath(formula, true)
    expect(html).toContain('katex-display')
    expect(html).not.toContain('katex-error')
  })

  it('returns a plain-text fallback signal for invalid math', () => {
    expect(renderPresentationMath(String.raw`\notARealCommand`)).toBeUndefined()
  })

  it('does not trust links embedded in formulas', () => {
    const html = renderPresentationMath(String.raw`\href{https://example.invalid}{x}`)
    expect(html).not.toMatch(/<a(?:\s|>)/)
    expect(html).not.toContain('href=')
  })
})
