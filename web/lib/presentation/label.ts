// MIT-licensed project file (not derived from DeepTutor sources).
import { inlineMathEnds } from '../math-spans'

/**
 * Directive labels are display text. Book metadata often carries Markdown
 * emphasis (`*Linear algebra*`), and the tutor escapes it into literal
 * asterisks, so the label is tokenized here: inline maths, code, strong and
 * emphasis only. Links, HTML and nested directives stay plain text.
 */
export type LabelToken =
  | { kind: 'text'; value: string }
  | { kind: 'math'; value: string }
  | { kind: 'code'; value: string }
  | { kind: 'strong'; children: LabelToken[] }
  | { kind: 'em'; children: LabelToken[] }

const TOKEN = new RegExp(
  [
    String.raw`(\$)`,
    '(`[^`\\n]+`)',
    String.raw`(\*\*(?=\S)(?:[^*\n]|\*(?!\*))*?\S\*\*)`,
    String.raw`(__(?=\S)(?:[^_\n]|_(?!_))*?\S__(?![\p{L}\p{N}]))`,
    String.raw`((?<![\p{L}\p{N}*])\*(?:[^\s*]|[^\s*][^*\n]*?[^\s*])\*(?![\p{L}\p{N}*]))`,
    String.raw`((?<![\p{L}\p{N}_])_(?:[^\s_]|[^\s_][^_\n]*?[^\s_])_(?![\p{L}\p{N}_]))`,
  ].join('|'),
  'gu'
)

/** Han, kana and Hangul are never slanted (clreq); emphasis there stays upright. */
export const hasCjk = (text: string) =>
  /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u.test(text)

export function labelTokens(text: string): LabelToken[] {
  const tokens: LabelToken[] = []
  const mathEnds = inlineMathEnds(text)
  // Each recursive call needs its own lastIndex.
  const pattern = new RegExp(TOKEN)
  let cursor = 0
  const push = (value: string) => {
    if (!value) return
    const last = tokens.at(-1)
    if (last?.kind === 'text') last.value += value
    else tokens.push({ kind: 'text', value })
  }
  for (let match; (match = pattern.exec(text)); ) {
    if (match[1]) {
      const end = mathEnds[match.index + 1]
      if (end <= match.index + 1) continue
      match[0] = text.slice(match.index, end + 1)
      match[1] = match[0]
      pattern.lastIndex = end + 1
    }
    push(text.slice(cursor, match.index))
    const [whole, math, code, strong, strongUnderscore, em, emUnderscore] = match
    if (math) tokens.push({ kind: 'math', value: math.slice(1, -1).replace(/，/g, ',') })
    else if (code) tokens.push({ kind: 'code', value: code.slice(1, -1) })
    else if (strong || strongUnderscore)
      tokens.push({ kind: 'strong', children: labelTokens(whole.slice(2, -2)) })
    else if (em || emUnderscore)
      tokens.push({ kind: 'em', children: labelTokens(whole.slice(1, -1)) })
    cursor = match.index + whole.length
  }
  push(text.slice(cursor))
  return tokens
}

/** The label without inline markers, for attributes such as an image's alternative text. */
export function labelPlainText(text: string): string {
  const plain = (tokens: LabelToken[]): string =>
    tokens
      .map(token =>
        token.kind === 'strong' || token.kind === 'em'
          ? plain(token.children)
          : token.kind === 'math'
            ? `$${token.value}$`
            : token.value
      )
      .join('')
  return plain(labelTokens(text))
}
