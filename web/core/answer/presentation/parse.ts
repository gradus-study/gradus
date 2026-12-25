// MIT-licensed project file (not derived from DeepTutor sources).
import { unified } from 'unified'
import remarkParse from 'remark-parse'
import remarkDirective from 'remark-directive'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'

import { repairChineseEmphasis } from '@/lib/markdown-display'
import { normalizePresentationProse } from './normalize'
import { protectedSpans } from './protected-spans'
import { directiveRegistry } from './registry'
import { type PresentationNode } from './types'

const parser = unified().use(remarkParse).use(remarkGfm).use(remarkDirective).use(remarkMath)

export function parsePresentation(content: string): PresentationNode {
  return parser.parse(content) as unknown as PresentationNode
}

function opaqueRanges(node: PresentationNode, content: string, protectMath: boolean): [number, number][] {
  const start = node.position?.start.offset
  const end = node.position?.end.offset
  if (
    ((node.type.endsWith('Directive') &&
      (node.type !== 'containerDirective' ||
        directiveRegistry[node.name ?? '']?.type !== node.type)) ||
      node.type === 'code' ||
      node.type === 'inlineCode' ||
      (protectMath && (node.type === 'math' || node.type === 'inlineMath'))) &&
    start !== undefined &&
    end !== undefined
  )
    return [[start, end]]
  if (node.type === 'containerDirective' && start !== undefined && end !== undefined) {
    const newline = content.indexOf('\n', start)
    const ranges: [number, number][] = [[start, newline < 0 ? end : Math.min(newline, end)]]
    const lastLine = content.lastIndexOf('\n', end - 1) + 1
    if (lastLine > start && /^:{3,}\s*$/.test(content.slice(lastLine, end)))
      ranges.push([lastLine, end])
    return [
      ...ranges,
      ...(node.children
        ?.filter(child => !child.data?.directiveLabel)
        .flatMap(child => opaqueRanges(child, content, protectMath)) ?? []),
    ]
  }
  return node.children?.flatMap(child => opaqueRanges(child, content, protectMath)) ?? []
}

function outsideProtected(content: string, transform: (text: string) => string, protectMath = false): string {
  const { mask, restore } = protectedSpans(content)
  const tree = parsePresentation(content)
  let masked = ''
  let cursor = 0
  const ranges = [...opaqueRanges(tree, content, protectMath), ...incompleteDirectiveRanges(content, tree)].sort(
    (a, b) => a[0] - b[0]
  )
  const merged: [number, number][] = []
  for (const range of ranges) {
    const previous = merged.at(-1)
    if (previous && range[0] <= previous[1]) previous[1] = Math.max(previous[1], range[1])
    else merged.push([...range])
  }
  for (const [start, end] of merged) {
    masked += content.slice(cursor, start)
    masked += mask(content.slice(start, end))
    cursor = end
  }
  masked += content.slice(cursor)
  masked = transform(masked)
  return restore(masked)
}

function literalRanges(node: PresentationNode): [number, number][] {
  const start = node.position?.start.offset
  const end = node.position?.end.offset
  if (
    ['code', 'inlineCode', 'math', 'inlineMath'].includes(node.type) &&
    start !== undefined &&
    end !== undefined
  )
    return [[start, end]]
  return node.children?.flatMap(literalRanges) ?? []
}

/** An incomplete label/attribute list is opaque until the next streamed token arrives. */
function incompleteDirectiveRanges(content: string, tree: PresentationNode): [number, number][] {
  const ranges: [number, number][] = []
  const literals = literalRanges(tree)
  for (const match of content.matchAll(/(?<![\w\\]):+[A-Za-z][\w-]*(?=[\[{])/g)) {
    if (literals.some(([start, end]) => match.index >= start && match.index < end)) continue
    let brackets = 0
    let braces = 0
    let quote = ''
    const lineEnd = content.indexOf('\n', match.index)
    const end = lineEnd < 0 ? content.length : lineEnd
    for (let i = match.index + match[0].length; i < end; i++) {
      const char = content[i]
      if (char === '\\') {
        i++
        continue
      }
      if (braces && (char === '"' || char === "'")) {
        quote = quote === char ? '' : quote || char
      } else if (!quote) {
        if (char === '[') brackets++
        if (char === ']' && brackets) brackets--
        if (!brackets && char === '{') braces++
        if (!brackets && char === '}' && braces) braces--
      }
      if (!brackets && !braces && !quote) {
        if (char === ']' && content[i + 1] === '{') continue
        break
      }
    }
    if (brackets > 0 || braces > 0 || quote) {
      ranges.push([match.index, end])
    }
  }
  return ranges
}

/** Only strict presentation prose is normalized; directive source stays opaque. */
export function preparePresentation(content: string, language?: string, streaming = false): string {
  const normalized = outsideProtected(content, normalizePresentationProse)
  if (!['zh', 'ja', 'ko'].some(prefix => language?.toLowerCase().startsWith(prefix))) {
    return normalized
  }
  return outsideProtected(
    normalized,
    text => {
      if (streaming) {
        const markers = [...text.matchAll(/\*\*/g)]
        if (markers.length % 2) {
          const opener = markers.at(-1)?.index
          if (opener !== undefined) text = `${text.slice(0, opener)}${text.slice(opener + 2)}`
        }
      }
      return repairChineseEmphasis(text, language)
    },
    true
  )
}

/** Keeps completed blank-line-delimited blocks prepared for one streamed response. */
export class IncrementalPresentationPreparer {
  private stableSource = ''
  private stableOutput = ''
  private language?: string
  private streaming?: boolean

  prepare(content: string, language?: string, streaming = true): string {
    if (
      language !== this.language ||
      streaming !== this.streaming ||
      !content.startsWith(this.stableSource)
    ) {
      this.stableSource = ''
      this.stableOutput = ''
      this.language = language
      this.streaming = streaming
    }

    const tail = content.slice(this.stableSource.length)
    const tree = parsePresentation(tail)
    const opaque = [...opaqueRanges(tree, tail, true), ...incompleteDirectiveRanges(tail, tree)]
    const separator = /\n[ \t]*\n/g
    const cjk = ['zh', 'ja', 'ko'].some(prefix => language?.toLowerCase().startsWith(prefix))
    const emphasisMarkers = cjk ? [...tail.matchAll(/\*\*/g)] : []
    let emphasisCursor = 0
    let emphasisCount = 0
    let boundary = this.stableSource.length
    for (const match of tail.matchAll(separator)) {
      const end = match.index + match[0].length
      while (emphasisCursor < emphasisMarkers.length && emphasisMarkers[emphasisCursor].index < match.index) {
        const marker = emphasisMarkers[emphasisCursor++]
        if (!opaque.some(([start, stop]) => marker.index >= start && marker.index < stop))
          emphasisCount++
      }
      if (match.index <= 0) continue
      if (opaque.some(([start, stop]) => start < end && stop > match.index)) continue
      if (emphasisCount % 2) continue
      boundary = this.stableSource.length + match.index
    }

    if (boundary > this.stableSource.length) {
      this.stableOutput += preparePresentation(content.slice(this.stableSource.length, boundary), language, false)
      this.stableSource = content.slice(0, boundary)
    }
    const tailOutput = preparePresentation(content.slice(this.stableSource.length), language, streaming)
    const trailingNewlines = this.stableOutput.match(/\n*$/)?.[0].length ?? 0
    const leadingNewlines = tailOutput.match(/^\n*/)?.[0].length ?? 0
    const overlap = Math.max(0, trailingNewlines + leadingNewlines - 2)
    return this.stableOutput + tailOutput.slice(overlap)
  }
}

/** Equation numbers are turn-scoped and shared by all prose segments of that turn. */
export function equationNumbers(content: string): ReadonlySet<string> {
  const numbers = new Set<string>()
  function visit(node: PresentationNode) {
    if (node.type === 'math') {
      const tag = /\\tag\{(\d+)\}/.exec(node.value ?? '')
      if (tag) numbers.add(tag[1])
    }
    node.children?.forEach(visit)
  }
  visit(parsePresentation(preparePresentation(content)))
  return numbers
}
