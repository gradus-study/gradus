// MIT-licensed project file (not derived from DeepTutor sources).
import { looksLikeDisplayMath } from '@/lib/latex-normalize'
import { mathSpanMatcher } from '../math-spans'
import { protectedSpans } from './protected-spans'

function mapTextGroups(
  math: string,
  transform: (text: string) => string,
  transformGroup: (text: string) => string = text => text
): string {
  let result = ''
  let cursor = 0
  for (const match of math.matchAll(/\\text\s*\{/g)) {
    if (match.index < cursor) continue
    let depth = 1
    let end = match.index + match[0].length
    for (; end < math.length && depth; end++) {
      if (math[end] === '\\') end++
      else if (math[end] === '{') depth++
      else if (math[end] === '}') depth--
    }
    if (depth) break
    result += transform(math.slice(cursor, match.index))
    result += transformGroup(math.slice(match.index, end))
    cursor = end
  }
  return result + transform(math.slice(cursor))
}

/** Repairs only unambiguous presentation mistakes; code and attributes stay opaque. */
export function normalizePresentationProse(content: string): string {
  const { mask, restore } = protectedSpans(content)
  // An unfinished code span/fence is protected too, including while streaming.
  let text = content.replace(
    /^ {0,3}(`{3,}|~{3,})[^\n]*(?:\n|$)[\s\S]*?(?:^ {0,3}\1[ \t]*(?=\n|$)|$(?![\s\S]))|(`+)[^\n]*?(?:\2|$(?![\s\S]))/gm,
    mask
  )
  const punctuation = (math: string) => mapTextGroups(math, text => text.replace(/，/g, ','))
  text = text.replace(
    mathSpanMatcher({
      inline: false,
      escapedDisplay: true,
      escapedDisplayClose: true,
      surroundingNewlines: true,
    }),
    math => mask(`\n\n$$\n${punctuation(math.trim().slice(2, -2)).trim()}\n$$\n\n`)
  )
  text = text.replace(
    /(?<!\\)((?:\\\\)*)\\\(([\s\S]*?)(?<!\\)\\\)/g,
    (_all, slashes: string, body: string) => `${slashes}$${body.trim()}$`
  )
  text = text.replace(
    /(?<!\\)((?:\\\\)*)\\\[([\s\S]*?)(?<!\\)\\\]/g,
    (all, slashes: string, body: string) =>
      looksLikeDisplayMath(body.trim()) ? `${slashes}\n$$\n${body.trim()}\n$$\n` : all
  )
  text = text.replace(
    mathSpanMatcher({ inline: false, surroundingNewlines: true }),
    math => `\n\n$$\n${math.trim().slice(2, -2).trim()}\n$$\n\n`
  )
  text = text.replace(mathSpanMatcher({ escapedDisplay: true, escapedInline: true }), punctuation)
  const lines = text.split('\n')
  const tableCells = (line: string) =>
    line
      .trim()
      .replace(/^\||\|$/g, '')
      .split(/(?<!\\)\|/)
  const separator = (line: string) =>
    Boolean(line.trim()) && tableCells(line).every(cell => /^\s*:?-+:?\s*$/.test(cell))
  let inTable = false
  for (let i = 0; i < lines.length; i++) {
    lines[i] = lines[i].replace(/^( {0,3}#{1,6})([^#\s])/, '$1 $2')
    const hasPipe = /(?<!\\)\|/.test(lines[i])
    inTable =
      (inTable && separator(lines[i])) ||
      (hasPipe && (inTable || /^\s*\|/.test(lines[i]) || separator(lines[i + 1] ?? '')))
    if (!inTable) continue
    lines[i] = lines[i].replace(mathSpanMatcher({ display: false }), math => {
      // GFM splits bare pipes; text groups require a text-mode command.
      return mapTextGroups(
        math,
        text =>
          text.replace(/(?<!\\)\|(?=[A-Za-z])/g, '\\vert ').replace(/(?<!\\)\|/g, '\\vert'),
        group =>
          group.replace(/(?<!\\)\|(?=[A-Za-z])/g, '\\textbar ').replace(/(?<!\\)\|/g, '\\textbar')
      )
    })
    if (i === 0 || !separator(lines[i])) continue
    const cells = tableCells(lines[i])
    const header = tableCells(lines[i - 1])
    if (cells.length !== header.length) {
      lines[i] = `|${header.map((_, n) => cells[n]?.trim() || '---').join('|')}|`
    }
  }
  text = lines
    .map(line => line.replace(/[ \t]+$/g, ''))
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
  return restore(text)
}
