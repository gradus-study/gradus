// MIT-licensed project file (not derived from DeepTutor sources).
import { nodeText, presentationId, type PresentationNode } from './types'

const positive = (value: string | null | undefined) => /^[1-9]\d*$/.test(value ?? '')
const requiredText = (value: string | null | undefined) => Boolean(value?.trim())

interface DirectiveRule {
  type: string
  valid: (attributes: Record<string, string | null | undefined>, label: string) => boolean
}

export const directiveRegistry: Readonly<Record<string, DirectiveRule>> = {
  cite: {
    type: 'textDirective',
    valid: (_a, label) => /^[1-9]\d*(?:\s*,\s*[1-9]\d*)*$/.test(label),
  },
  references: { type: 'containerDirective', valid: () => true },
  ref: {
    type: 'leafDirective',
    valid: a => (a.kind === 'exercise_bank' ? a.n == null : positive(a.n)),
  },
  figure: {
    type: 'leafDirective',
    valid: a => positive(a.n) && requiredText(a.label) && requiredText(a.src),
  },
  table: { type: 'containerDirective', valid: () => true },
  eqref: { type: 'textDirective', valid: a => a.n == null || positive(a.n) },
  exercise: { type: 'textDirective', valid: a => requiredText(a.id) },
  viz: {
    type: 'leafDirective',
    valid: a => requiredText(a.handle) && ['pending', 'ready', 'failed'].includes(a.status ?? ''),
  },
  code: { type: 'containerDirective', valid: () => true },
}

interface Options {
  scope: string
  streaming?: boolean
}

function diagnostic(message: string, streaming?: boolean) {
  if (!streaming && process.env.NODE_ENV === 'development') {
    console.debug('[presentation]', message)
  }
}

/** Directive structure comes from remark-directive; prose is never inspected for captions. */
export function remarkPresentation(options: Options) {
  return (tree: unknown, file?: { value?: unknown }) => {
    function visit(node: PresentationNode, quoteDepth = 0) {
      if (node.type === 'blockquote') quoteDepth++
      if (node.type === 'heading' && node.depth) {
        node.depth = Math.min(node.depth + 2, 4)
      }
      if (node.type === 'math' || node.type === 'inlineMath') {
        const tag = node.type === 'math' ? /\\tag\{(\d+)\}/.exec(node.value ?? '') : null
        node.data = {
          hName: node.type === 'math' ? 'div' : 'span',
          hProperties: {
            'data-presentation': 'math',
            'data-label': node.value ?? '',
            'data-attributes': JSON.stringify({
              display: node.type === 'math' ? 'true' : 'false',
              ...(tag ? { id: presentationId(options.scope, 'equation', tag[1]) } : {}),
            }),
          },
          hChildren: [],
        }
      }
      if (node.type.endsWith('Directive')) {
        const attributes = node.attributes ?? {}
        const labelNode =
          node.type === 'containerDirective'
            ? node.children?.find(child => child.data?.directiveLabel)
            : undefined
        const label =
          node.type === 'containerDirective'
            ? labelNode
              ? nodeText(labelNode)
              : ''
            : nodeText(node)
        const rule = directiveRegistry[node.name ?? '']
        const start = node.position?.start.offset
        const end = node.position?.end.offset
        const source = typeof file?.value === 'string' ? file.value : undefined
        const original =
          source !== undefined && start !== undefined && end !== undefined
            ? source.slice(start, end).replace(/\n([^\n]*)/g, (_all, line: string) => {
                for (let i = 0; i < quoteDepth; i++) line = line.replace(/^[ \t]*>[ \t]?/, '')
                return `\n${line}`
              })
            : undefined
        const openingFence = original?.match(/^(:{3,})/)?.[1]
        const closingFence = original
          ?.slice(original.lastIndexOf('\n') + 1)
          .match(/^(?:[ \t]*>[ \t]?)*[ \t]*(:{3,})[ \t]*$/)?.[1]
        const closed =
          node.type !== 'containerDirective' ||
          original === undefined ||
          Boolean(openingFence && closingFence && closingFence.length >= openingFence.length)
        const known = rule?.type === node.type && rule.valid(attributes, label) && closed
        const literal =
          original !== undefined &&
          (!rule || rule.type !== node.type || (node.type !== 'containerDirective' && !label))
        if (!known)
          diagnostic(`Unsupported or incomplete directive: ${node.name}`, options.streaming)
        node.data = {
          ...node.data,
          hName: node.type === 'textDirective' ? 'span' : 'div',
          hProperties: {
            'data-presentation': literal ? 'literal' : known ? node.name : 'unknown',
            'data-directive-kind': node.type,
            'data-label': label,
            ...(literal ? { 'data-source': original } : {}),
            'data-attributes': JSON.stringify(attributes),
          },
        }
        if (literal) {
          node.children = []
        } else if (node.type === 'containerDirective') {
          node.children = node.children?.filter(child => !child.data?.directiveLabel)
        } else {
          node.children = []
        }
      }
      if (node.type === 'code' && !node.data?.directiveLabel) {
        node.data = { ...node.data, hProperties: { 'data-block-code': true } }
        // No language is invented; the renderer still preserves the literal program.
        if (!node.lang) diagnostic('Code fence has no language', options.streaming)
      }
      if (node.type === 'delete') node.data = { ...node.data, hName: 'span' }
      if (node.type === 'listItem' && 'checked' in node) delete node.checked
      node.children?.forEach(child => visit(child, quoteDepth))
    }
    visit(tree as PresentationNode)
  }
}
