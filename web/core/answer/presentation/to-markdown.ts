// MIT-licensed project file (not derived from DeepTutor sources).
import { parsePresentation } from './parse'
import { directiveRegistry } from './registry'
import { nodeText, type PresentationNode } from './types'

/**
 * Converts a chat answer that uses presentation directives into plain Markdown
 * a note editor understands. Maths and code are never touched: only directive
 * ranges are rewritten. Directives without an equivalent keep their text.
 */
const isDirective = (node: PresentationNode) => node.type.endsWith('Directive')
const isLabel = (node: PresentationNode) => Boolean(node.data?.directiveLabel)

function outermostDirectives(nodes: PresentationNode[] | undefined): PresentationNode[] {
  return (nodes ?? []).flatMap(node => (isDirective(node) ? [node] : outermostDirectives(node.children)))
}

/** Paired brackets, as in x[n], are allowed in the text of an image; a lone one, as in [0,1), would end it. */
function imageAlt(label: string): string {
  let open = 0
  for (const mark of label.match(/[[\]]/g) ?? []) {
    open += mark === '[' ? 1 : -1
    if (open < 0) break
  }
  if (open === 0) return label
  // Those inside maths stay as they are: a backslash would change the formula.
  return label.replace(/\$(?:\\.|[^$\\\n])+\$|[[\]]/g, part => (part.length > 1 ? part : `\\${part}`))
}

function labelOf(node: PresentationNode): string {
  if (node.type !== 'containerDirective') return nodeText(node)
  const label = node.children?.find(isLabel)
  return label ? nodeText(label) : ''
}

function convertRange(content: string, start: number, end: number, nodes: PresentationNode[]): string {
  let out = ''
  let cursor = start
  for (const node of nodes) {
    const from = node.position?.start.offset
    const to = node.position?.end.offset
    if (from === undefined || to === undefined || from < cursor || to > end) continue
    out += content.slice(cursor, from) + convertDirective(content, node)
    cursor = to
  }
  return out + content.slice(cursor, end)
}

function containerBody(content: string, node: PresentationNode): string {
  const body = node.children?.filter(child => !isLabel(child)) ?? []
  const start = body[0]?.position?.start.offset
  const end = body.at(-1)?.position?.end.offset
  if (start === undefined || end === undefined) return ''
  return convertRange(content, start, end, outermostDirectives(body))
}

function convertDirective(content: string, node: PresentationNode): string {
  const name = node.name ?? ''
  const attributes = node.attributes ?? {}
  const label = labelOf(node)
  const source = content.slice(node.position?.start.offset, node.position?.end.offset)
  const known = directiveRegistry[name]?.type === node.type
  if (!known && !label && node.type !== 'containerDirective') return source

  if (name === 'cite' && known) {
    const numbers = label.split(',').map(part => part.trim()).join(', ')
    const loc = attributes.loc?.trim()
    return `[${numbers}${loc ? `, ${loc}` : ''}]`
  }
  if (name === 'references' && known) {
    const items = (node.children ?? [])
      .filter(child => child.type === 'leafDirective' && child.name === 'ref')
      .map(child => {
        const text = nodeText(child).trim()
        const n = child.attributes?.n
        return `${n ? `${n}.` : '-'} ${text}`
      })
    return [label ? `### ${label}` : '', items.join('\n')].filter(Boolean).join('\n\n')
  }
  if (name === 'figure' && known && attributes.src) return `![${imageAlt(label)}](${attributes.src})`
  if (node.type === 'containerDirective') {
    const body = containerBody(content, node)
    return [label ? `**${label}**` : '', body].filter(Boolean).join('\n\n')
  }
  return label
}

export function presentationToMarkdown(content: string): string {
  if (!/:[A-Za-z]/.test(content)) return content
  const tree = parsePresentation(content)
  return convertRange(content, 0, content.length, outermostDirectives(tree.children))
}
