// MIT-licensed project file (not derived from DeepTutor sources).
'use client'

import {
  createContext,
  useContext,
  useId,
  useMemo,
  useRef,
  type MouseEvent,
  type ReactNode,
} from 'react'
import dynamic from 'next/dynamic'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkDirective from 'remark-directive'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import 'katex/dist/katex.min.css'
import { ArrowUpRight, CircleCheck, CircleX, Loader2 } from 'lucide-react'
import { useTranslation } from 'react-i18next'

import { ChatImageGalleryProvider, ChatImageView } from '@/components/chat/ChatImageGallery'
import { FormulaBlock, FormulaClickCopy } from '@/components/common/FormulaCopy'
import type { MarkdownRendererProps } from '@/components/common/markdown-renderer-types'
import { markdownUrlTransform } from '@/core/answer/markdown-display'
import { renderPresentationMath } from '@/core/answer/presentation/math'
import { rehypeDirAuto } from '@/core/answer/rehype-dir-auto'
import { equationNumbers, IncrementalPresentationPreparer } from '@/core/answer/presentation/parse'
import { hasCjk, labelPlainText, labelTokens, type LabelToken } from '@/core/answer/presentation/label'
import { remarkPresentation } from '@/core/answer/presentation/registry'
import { presentationId } from '@/core/answer/presentation/types'
import Tooltip from '@/shared/ui/Tooltip'

const CodeBlock = dynamic(() => import('../RichCodeBlock'), { ssr: false })

export interface PresentationRendererProps {
  content: string
  language?: string
  scope?: string
  /** Whole turn text supplies equation targets across independently mounted segments. */
  turnContent?: string
  streaming?: boolean
  onCitationClick?: MarkdownRendererProps['onCitationClick']
  citationLinkFor?: MarkdownRendererProps['citationLinkFor']
  citationVersion?: string | number
}

function Formula({ value, display = false }: { value: string; display?: boolean }) {
  const html = renderPresentationMath(value, display)
  return html === undefined ? (
    <span>{value}</span>
  ) : (
    <span dangerouslySetInnerHTML={{ __html: html }} />
  )
}

/** Labels permit text, inline maths, code and emphasis; never HTML, links, or nested directives. */
function Label({ text }: { text: string }) {
  return <>{labelNodes(labelTokens(text))}</>
}

function labelNodes(tokens: LabelToken[]): ReactNode[] {
  return tokens.map((token, index) => {
    switch (token.kind) {
      case 'math':
        return <Formula key={index} value={token.value} />
      case 'code':
        return (
          <code key={index} className="rounded bg-[var(--muted)] px-1 font-mono text-[0.9em]">
            {token.value}
          </code>
        )
      case 'strong':
        return <strong key={index}>{labelNodes(token.children)}</strong>
      case 'em':
        // Chinese, Japanese and Korean text is never slanted (clreq).
        return hasCjk(tokenSource(token)) ? (
          <span key={index}>{labelNodes(token.children)}</span>
        ) : (
          <em key={index}>{labelNodes(token.children)}</em>
        )
      default:
        return token.value
    }
  })
}

function tokenSource(token: LabelToken): string {
  return token.kind === 'strong' || token.kind === 'em'
    ? token.children.map(tokenSource).join('')
    : token.value
}

const LANDED_CLASS = 'citation-entry-emphasis'

/** Scrolls an in-page target into view and flashes it once, so the eye finds where it landed. */
function land(id: string) {
  const target = document.getElementById(id)
  if (!target) return
  target.scrollIntoView?.({ block: 'nearest' })
  target.classList.remove(LANDED_CLASS)
  void target.offsetWidth
  target.classList.add(LANDED_CLASS)
  window.setTimeout(() => target.classList.remove(LANDED_CLASS), 2000)
}

const modified = (event: MouseEvent<HTMLAnchorElement>) =>
  Boolean(event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)

interface RenderContextValue {
  scope: string
  equations: ReadonlySet<string>
  onCitationClick?: PresentationRendererProps['onCitationClick']
  citationLinkFor?: PresentationRendererProps['citationLinkFor']
}

const RenderContext = createContext<RenderContextValue | null>(null)

function useRenderContext() {
  const context = useContext(RenderContext)
  if (!context) throw new Error('Presentation components require their renderer')
  return context
}

/** A citation number: opens its source when one resolves, otherwise lands on its reference entry. */
function ReferenceLink({ n, children }: { n: string; children: ReactNode }) {
  const { scope, citationLinkFor, onCitationClick } = useRenderContext()
  const target = citationLinkFor?.(n)
  const href = markdownUrlTransform(target?.href ?? `#${presentationId(scope, 'ref', n)}`)
  return (
    <a
      href={href || undefined}
      className="presentation-xref"
      {...(target?.external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
      onClick={event => {
        if (modified(event)) return
        if (onCitationClick?.([n], '')) {
          event.preventDefault()
        } else if (!target) {
          event.preventDefault()
          land(presentationId(scope, 'ref', n))
        }
      }}
    >
      {children}
    </a>
  )
}

/** The quiet trailing control of a reference entry or source note; absent when nothing resolves. */
function SourceLink({ n }: { n: string }) {
  const { t } = useTranslation()
  const { citationLinkFor, onCitationClick } = useRenderContext()
  const target = citationLinkFor?.(n)
  const href = target ? markdownUrlTransform(target.href) : undefined
  if (!href) return null
  const label = target?.external
    ? t('Open in browser')
    : target?.page
      ? t('Open page {{page}} in reader', { page: target.page })
      : t('Open in reader')
  return (
    <Tooltip label={label} side="top">
      <a
        href={href}
        className="presentation-source-link"
        aria-label={label}
        {...(target?.external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
        onClick={event => {
          if (modified(event)) return
          if (onCitationClick?.([n], '')) event.preventDefault()
        }}
      >
        <ArrowUpRight size={14} aria-hidden="true" />
      </a>
    </Tooltip>
  )
}

/** An equation reference names its target in the sentence and points at it on hover or focus. */
function EquationReference({ n, children }: { n: string; children: ReactNode }) {
  const { scope } = useRenderContext()
  const id = presentationId(scope, 'equation', n)
  const point = (on: boolean) => document.getElementById(id)?.toggleAttribute('data-referenced', on)
  return (
    <a
      href={`#${id}`}
      className="presentation-eqref"
      onMouseEnter={() => point(true)}
      onMouseLeave={() => point(false)}
      onFocus={() => point(true)}
      onBlur={() => point(false)}
      onClick={event => {
        if (modified(event)) return
        event.preventDefault()
        land(id)
      }}
    >
      {children}
    </a>
  )
}

function Citation({ ids, locator = '' }: { ids: string[]; locator?: string }) {
  return (
    <span className="citation-group mx-0.5 text-[0.78em] leading-snug text-[var(--muted-foreground)]">
      [
      {ids.map((n, index) => (
        <span key={`${n}-${index}`}>
          {index ? ', ' : ''}
          <ReferenceLink n={n}>{n}</ReferenceLink>
        </span>
      ))}
      {locator ? `, ${locator}` : ''}]
    </span>
  )
}

function Directive({
  name,
  kind,
  label,
  source,
  attributes,
  children,
}: {
  name: string
  kind: string
  label: string
  source: string
  attributes: Record<string, string>
  children: ReactNode
}) {
  const { t } = useTranslation()
  const { scope, equations } = useRenderContext()
  const title = <Label text={label} />
  switch (name) {
    case 'literal':
      return kind === 'textDirective' ? (
        <>{source}</>
      ) : (
        <div className="whitespace-pre-wrap">{source}</div>
      )
    case 'math':
      return attributes.display === 'true' ? (
        <FormulaBlock className="my-4">
          <div
            id={attributes.id}
            className={`max-w-full scroll-mt-20 overflow-x-auto${attributes.id ? ' presentation-equation' : ''}`}
          >
            <Formula value={label} display />
          </div>
        </FormulaBlock>
      ) : (
        <Formula value={label} />
      )
    case 'cite':
      return <Citation ids={label.split(/\s*,\s*/)} locator={attributes.loc} />
    case 'eqref':
      return attributes.n && equations.has(attributes.n) ? (
        <EquationReference n={attributes.n}>{title}</EquationReference>
      ) : (
        title
      )
    case 'exercise':
      return title
    case 'ref':
      return (
        <p
          id={attributes.n ? presentationId(scope, 'ref', attributes.n) : undefined}
          className="presentation-ref"
        >
          <span className="presentation-ref-number">{attributes.n ? `[${attributes.n}]` : ''}</span>
          <span className="min-w-0">
            {title}
            {attributes.n ? <SourceLink n={attributes.n} /> : null}
          </span>
        </p>
      )
    case 'references':
      return (
        <section className="presentation-references">
          {label ? <h3 className="mb-3 font-semibold">{title}</h3> : null}
          {children}
        </section>
      )
    case 'viz': {
      const Icon =
        attributes.status === 'failed'
          ? CircleX
          : attributes.status === 'ready'
            ? CircleCheck
            : Loader2
      return (
        <div
          role="status"
          data-viz-status={attributes.status}
          aria-busy={attributes.status === 'pending'}
          className="my-4 flex items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--muted)] p-4 text-[var(--muted-foreground)]"
        >
          <Icon
            role="img"
            aria-label={t(
              attributes.status === 'failed'
                ? 'Failed'
                : attributes.status === 'ready'
                  ? 'Ready'
                  : 'Loading...'
            )}
            size={16}
            className={
              attributes.status === 'pending'
                ? 'animate-spin motion-reduce:animate-none'
                : undefined
            }
          />
          {title}
        </div>
      )
    }
    case 'figure': {
      const src = markdownUrlTransform(attributes.src)
      return (
        <figure className="md-figure">
          {src ? (
            <ChatImageView src={src} alt={labelPlainText(label)} caption={labelPlainText(label)} />
          ) : null}
          <figcaption className="md-figcaption">{caption()}</figcaption>
        </figure>
      )
    }
    case 'table':
      return (
        <figure className="md-table-figure presentation-table">
          {label || attributes.label ? (
            <figcaption className="md-figcaption">{caption(false)}</figcaption>
          ) : null}
          {children}
          {note()}
        </figure>
      )
    case 'code':
      return (
        <figure className="my-4">
          {label || attributes.label ? (
            <figcaption className="mb-2 text-sm font-medium">{caption(false)}</figcaption>
          ) : null}
          {children}
          {note()}
        </figure>
      )
    default:
      return kind === 'containerDirective' ? (
        <>{children}</>
      ) : kind === 'leafDirective' ? (
        <p>{title}</p>
      ) : (
        title
      )
  }
  function note() {
    return attributes.note ? (
      <span className="md-figure-source block text-sm text-[var(--muted-foreground)]">
        <Label text={attributes.note} />
        {attributes.source ? <SourceLink n={attributes.source} /> : null}
      </span>
    ) : null
  }
  function caption(includeNote = true) {
    return (
      <>
        <span className="md-figure-title">
          {attributes.label ? (
            <>
              <Label text={attributes.label} />
              {label ? ' ' : ''}
            </>
          ) : null}
          {title}
        </span>
        {includeNote ? note() : null}
      </>
    )
  }
}

// Stable component identities preserve image/code state across streamed updates.
const components: Components = {
  span: ({ node, children, ...props }) => {
    const name = node?.properties['data-presentation']
    return typeof name === 'string' ? (
      renderDirective(node?.properties, children)
    ) : (
      <span {...props}>{children}</span>
    )
  },
  div: ({ node, children, ...props }) => {
    const name = node?.properties['data-presentation']
    return typeof name === 'string' ? (
      renderDirective(node?.properties, children)
    ) : (
      <div {...props}>{children}</div>
    )
  },
  h3: ({ children, dir }) => (
    <h3 dir={dir} className="mt-6 mb-3 text-lg font-semibold">
      {children}
    </h3>
  ),
  h4: ({ children, dir }) => (
    <h4 dir={dir} className="mt-5 mb-2 text-base font-semibold">
      {children}
    </h4>
  ),
  p: ({ children, dir }) => (
    <p dir={dir} className="my-4 leading-relaxed">
      {children}
    </p>
  ),
  ul: ({ children, dir }) => (
    <ul dir={dir} className="my-4 list-disc ps-6">
      {children}
    </ul>
  ),
  ol: ({ children, dir, start }) => (
    <ol dir={dir} start={start} className="my-4 list-decimal ps-6">
      {children}
    </ol>
  ),
  blockquote: ({ children, dir }) => (
    <blockquote
      dir={dir}
      className="my-4 border-s-[3px] border-[var(--border)] ps-4 text-[var(--muted-foreground)]"
    >
      {children}
    </blockquote>
  ),
  pre: ({ children, id }) => (
    <div dir="ltr" id={id}>
      {children}
    </div>
  ),
  code: ({ node, className, children, ...props }) => {
    const raw = String(children).replace(/\n$/, '')
    if (node?.properties.id)
      return (
        <code className={className} {...props} id={String(node.properties.id)}>
          {children}
        </code>
      )
    const language = /language-([\w+#.-]+)/.exec(className ?? '')?.[1]
    const block = node?.properties['data-block-code'] || language || String(children).endsWith('\n')
    if (block && !language) {
      return (
        <pre className="my-4 overflow-x-auto rounded-lg bg-[var(--muted)] p-4">
          <code>{raw}</code>
        </pre>
      )
    }
    return block ? (
      <CodeBlock raw={raw} lang={language === 'pseudocode' ? 'text' : (language ?? 'text')} />
    ) : (
      <code className="rounded bg-[var(--muted)] px-1 font-mono" {...props}>
        {children}
      </code>
    )
  },
  table: ({ children }) => (
    <div className="my-3 max-w-full overflow-x-auto">
      <table className="min-w-full text-start">{children}</table>
    </div>
  ),
  th: ({ children, dir, style }) => (
    <th
      dir={dir}
      style={style}
      className="border-b border-[var(--border)] px-3 py-2 text-start font-semibold"
    >
      {children}
    </th>
  ),
  td: ({ children, dir, style }) => (
    <td dir={dir} style={style} className="px-3 py-2">
      {children}
    </td>
  ),
  a: ({ children }) => <>{children}</>,
  img: ({ alt }) => <>{alt}</>,
}
function renderDirective(properties: Record<string, unknown> | undefined, children: ReactNode) {
  return (
    <Directive
      name={String(properties?.['data-presentation'] ?? 'unknown')}
      kind={String(properties?.['data-directive-kind'] ?? '')}
      label={String(properties?.['data-label'] ?? '')}
      source={String(properties?.['data-source'] ?? '')}
      attributes={
        JSON.parse(String(properties?.['data-attributes'] ?? '{}')) as Record<string, string>
      }
    >
      {children}
    </Directive>
  )
}
export function PresentationRenderer({
  content,
  language,
  scope: providedScope,
  turnContent,
  streaming,
  onCitationClick,
  citationLinkFor,
  citationVersion,
}: PresentationRendererProps) {
  const generatedScope = useId()
  const rootRef = useRef<HTMLDivElement>(null)
  const preparerRef = useRef<IncrementalPresentationPreparer | null>(null)
  preparerRef.current ??= new IncrementalPresentationPreparer()
  const scope = providedScope ?? generatedScope
  const prepared = useMemo(
    () => preparerRef.current!.prepare(content, language, streaming),
    [content, language, streaming]
  )
  const equations = useMemo(() => equationNumbers(turnContent ?? prepared), [turnContent, prepared])
  const context = useMemo(
    () => ({
      scope,
      equations,
      onCitationClick,
      citationLinkFor,
    }),
    [scope, equations, onCitationClick, citationLinkFor]
  )
  return (
    <RenderContext.Provider value={context}>
      <ChatImageGalleryProvider>
        <div
          ref={rootRef}
          className="md-renderer presentation-renderer prose max-w-none"
          data-presentation-mode="tm.presentation.v2"
          data-citation-version={citationVersion}
        >
          <ReactMarkdown
            remarkPlugins={[
              remarkGfm,
              remarkMath,
              remarkDirective,
              [remarkPresentation, { scope, streaming }],
            ]}
            rehypePlugins={[rehypeDirAuto]}
            components={components}
            skipHtml
            urlTransform={markdownUrlTransform}
          >
            {prepared}
          </ReactMarkdown>
        </div>
        <FormulaClickCopy scopeRef={rootRef} />
      </ChatImageGalleryProvider>
    </RenderContext.Provider>
  )
}
