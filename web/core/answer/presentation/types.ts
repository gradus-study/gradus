// MIT-licensed project file (not derived from DeepTutor sources).
export type PresentationMode = 'tm.presentation.v2'

/** A conservative fast path keeps unformatted prose visible before the parser chunk loads. */
export function isPlainPresentationText(content: string): boolean {
  return (
    !/[\\$#*_[\]`<>|:\n\r~!+&@-]/.test(content) &&
    !/^\s*\d+[.)]\s/.test(content) &&
    !/\bwww\./i.test(content)
  )
}

/** Only what teaching wrote follows its format; an answer of academic affairs is ordinary Markdown. */
export function presentationMode(
  capability?: string,
  answeredBy?: 'academic'
): PresentationMode | undefined {
  return capability === 'tm_mastery' && !answeredBy ? 'tm.presentation.v2' : undefined
}

export interface PresentationNode {
  type: string
  name?: string
  value?: string
  lang?: string | null
  depth?: number
  attributes?: Record<string, string | null | undefined>
  children?: PresentationNode[]
  data?: Record<string, unknown>
  position?: {
    start: { offset?: number; line: number }
    end: { offset?: number; line: number }
  }
}

/** Label text keeps its inline maths, code and emphasis markers for the label renderer. */
export function nodeText(node: PresentationNode): string {
  if (node.type === 'inlineMath') return `$${node.value ?? ''}$`
  if (node.type === 'inlineCode') return `\`${node.value ?? ''}\``
  const inner = node.value ?? node.children?.map(nodeText).join('') ?? ''
  if (node.type === 'emphasis') return `*${inner}*`
  if (node.type === 'strong') return `**${inner}**`
  return inner
}

export function presentationId(scope: string, kind: string, n: string): string {
  // Fragment IDs contain no percent escapes: native modified clicks must find the same ID.
  const safeScope = Array.from(scope, char => char.codePointAt(0)!.toString(16)).join('-')
  return `presentation-${safeScope}-${kind}-${n}`
}
