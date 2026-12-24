// MIT-licensed project file (not derived from DeepTutor sources).
import { extractTexAnnotation } from '@/lib/selection-text'

/**
 * The LaTeX a learner takes away when copying one rendered formula.
 *
 * The source comes from the `annotation[encoding="application/x-tex"]` that
 * KaTeX's default htmlAndMathml output embeds in every formula. It is the
 * exact string KaTeX parsed, so it survives every rendering path (react-
 * markdown + rehype-katex, `renderToString` HTML, raw HTML) without a second
 * copy of the source in the DOM. The copied text carries no `$`/`$$`
 * delimiters and no equation number: a number belongs to this answer, not to
 * the document the formula is pasted into.
 */
export function formulaCopyText(tex: string): string {
  let body = stripDelimiters(tex.trim())
  body = stripTags(body)
  // Inline `\tag{7-10}` is rewritten to `\quad\text{(7-10)}` before KaTeX
  // sees it (latex-normalize.ts), so the number arrives as trailing text.
  body = body.replace(/(?:\s*\\quad\s*\\text\s*\{\([^{}]*\)\})+\s*$/, '')
  return body.trim()
}

/**
 * The formula a pointer or focus target belongs to, outermost KaTeX root
 * first. A focused display-formula block stands for the formula inside it.
 */
export function formulaRootFor(target: EventTarget | null, scope: Element): Element | null {
  if (!(target instanceof Element) || !scope.contains(target)) return null
  const root =
    target.closest('.katex-display') ??
    target.closest('.katex') ??
    (target.matches('[data-formula-block]') ? target.querySelector('.katex-display') : null)
  if (!root || !scope.contains(root) || root.closest('.katex-error')) return null
  return root
}

/** The element a selected formula highlights: a display formula's whole block, else the formula. */
export function formulaHighlightTarget(root: Element): Element {
  return (root.matches('.katex-display') && root.closest('[data-formula-block]')) || root
}

/** Copyable LaTeX for a rendered formula, or null when KaTeX left no source. */
export function formulaSource(root: Element): string | null {
  const tex = extractTexAnnotation(root)
  if (!tex) return null
  return formulaCopyText(tex) || null
}

const DELIMITERS: ReadonlyArray<readonly [string, string]> = [
  ['$$', '$$'],
  ['\\[', '\\]'],
  ['\\(', '\\)'],
  ['$', '$'],
]

function stripDelimiters(value: string): string {
  for (const [open, close] of DELIMITERS) {
    if (
      value.length >= open.length + close.length &&
      value.startsWith(open) &&
      value.endsWith(close) &&
      // `\$` before the closing dollar is an escaped literal, not a delimiter.
      !(close === '$' && value.endsWith('\\$'))
    ) {
      return value.slice(open.length, value.length - close.length).trim()
    }
  }
  return value
}

/** Drop `\tag{...}` and `\tag*{...}` with their balanced argument. */
function stripTags(body: string): string {
  if (!body.includes('\\tag')) return body
  let out = ''
  let i = 0
  while (i < body.length) {
    if (body[i] !== '\\') {
      out += body[i]
      i += 1
      continue
    }
    // `\\tag` is a line break followed by the letters "tag", not a command.
    const command = /^\\([a-zA-Z]+)(\*?)/.exec(body.slice(i))
    if (!command || command[1] !== 'tag') {
      const width = command ? command[0].length : Math.min(2, body.length - i)
      out += body.slice(i, i + width)
      i += width
      continue
    }
    let argument = i + command[0].length
    while (/\s/.test(body[argument] ?? '')) argument += 1
    const close = body[argument] === '{' ? matchingBrace(body, argument) : -1
    if (close === -1) {
      out += command[0]
      i += command[0].length
      continue
    }
    out = out.replace(/[ \t]+$/, '')
    i = close + 1
  }
  return out
}

function matchingBrace(text: string, open: number): number {
  let depth = 0
  for (let i = open; i < text.length; i += 1) {
    const char = text[i]
    if (char === '\\') {
      i += 1
      continue
    }
    if (char === '{') depth += 1
    else if (char === '}') {
      depth -= 1
      if (depth === 0) return i
    }
  }
  return -1
}

export interface FormulaLineRect {
  left: number
  top: number
  right: number
  bottom: number
}

/**
 * The full ink box of an inline formula, one rectangle per line it occupies.
 *
 * An inline `.katex` is an inline box, so its own rectangle is only the line
 * box: a matrix or a fraction sticks out above and below it. Each top-level
 * `.base` is an inline-block whose strut spans the formula's whole height and
 * depth, and KaTeX may break a line between bases, so the union of the bases
 * that share a line is that line's box. Measuring, rather than restyling the
 * formula, leaves its layout and line breaking untouched.
 */
export function formulaLineRects(formula: Element): FormulaLineRect[] {
  const parts = Array.from(formula.querySelectorAll(':scope > .katex-html > .base'))
  const rects = (parts.length > 0 ? parts : [formula])
    .map(part => part.getBoundingClientRect())
    .filter(rect => rect.width > 0 || rect.height > 0)
    .sort((a, b) => a.top - b.top || a.left - b.left)
  const lines: FormulaLineRect[] = []
  for (const rect of rects) {
    // Bases on one line overlap vertically; a base below every box so far starts a new line.
    const line = lines.find(box => rect.top < box.bottom && rect.bottom > box.top)
    if (line) {
      line.left = Math.min(line.left, rect.left)
      line.top = Math.min(line.top, rect.top)
      line.right = Math.max(line.right, rect.right)
      line.bottom = Math.max(line.bottom, rect.bottom)
    } else {
      lines.push({ left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom })
    }
  }
  return lines
}
