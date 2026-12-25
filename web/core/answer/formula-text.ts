// MIT-licensed project file (not derived from DeepTutor sources).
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
