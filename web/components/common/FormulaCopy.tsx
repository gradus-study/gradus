// MIT-licensed project file (not derived from DeepTutor sources).
'use client'

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react'
import { createPortal } from 'react-dom'
import { useTranslation } from 'react-i18next'

import { copyText } from '@/lib/clipboard'
import {
  formulaHighlightTarget,
  formulaLineRects,
  formulaRootFor,
  formulaSource,
  type FormulaLineRect,
} from '@/lib/formula-copy'
import TooltipLayer from '@/shared/ui/TooltipLayer'

type Outcome = 'copied' | 'failed'

/** How long the copied highlight and the "Copied LaTeX" label stay on the formula. */
export const FORMULA_FEEDBACK_MS = 375
/** How long the highlight takes to fade out; matches the CSS transition. */
export const FORMULA_FADE_OUT_MS = 700
/** A pointer that travels further than this between press and release was selecting text. */
const DRAG_SLOP_PX = 4
/** Marks the formula just copied; styled like an equation reference's target. */
const SELECTED_ATTRIBUTE = 'data-formula-selected'
const LIVE_REGION_ID = 'formula-copy-status'
/** The one hidden node every formula's aria-describedby points at. */
export const FORMULA_HINT_ID = 'formula-copy-hint'
/** Controls a click inside a formula belongs to, such as an equation reference. */
const INTERACTIVE = 'a, button, input, select, textarea, label, [role="button"], [role="link"]'
const noop = () => undefined

/**
 * A display formula: it scrolls inside its own block and takes keyboard focus,
 * so Enter or Space copies it.
 */
export function FormulaBlock({
  children,
  className = '',
}: {
  children: ReactNode
  className?: string
}) {
  return (
    <span
      tabIndex={0}
      data-formula-block=""
      aria-describedby={FORMULA_HINT_ID}
      className={`formula-block block ${className}`}
    >
      {children}
    </span>
  )
}

/**
 * A visually hidden node on <body>, created once. Shared nodes keep the
 * answers' own markup holding nothing but the answer.
 */
function bodyNode(id: string, setup: (node: HTMLElement) => void): HTMLElement {
  const existing = document.getElementById(id)
  if (existing) return existing
  const node = document.createElement('div')
  node.id = id
  node.className = 'sr-only'
  setup(node)
  document.body.appendChild(node)
  return node
}

/**
 * The polite live region exists before its first message, so the change is announced.
 * It is a bare live region, not role="status": it lives on the page body, and a status
 * role there would collide with the status elements that answers render themselves.
 */
function formulaLiveRegion(): HTMLElement {
  return bodyNode(LIVE_REGION_ID, node => {
    node.setAttribute('aria-live', 'polite')
    node.setAttribute('aria-atomic', 'true')
  })
}

/** Inline formulas come from KaTeX markup, so they get their description from the DOM. */
function describeInlineFormulas(scope: Element) {
  scope.querySelectorAll('.katex:not([aria-describedby])').forEach(formula => {
    if (!formula.closest('.katex-display'))
      formula.setAttribute('aria-describedby', FORMULA_HINT_ID)
  })
}

interface Feedback {
  outcome: Outcome
  /** The copied formula: a display block, or an inline `.katex`. */
  target: Element
  anchor: RefObject<HTMLElement | null>
  id: number
  /** The label is gone and the highlight is fading out. */
  leaving: boolean
}

/**
 * The copied highlight over an inline formula, drawn as fixed boxes over its
 * measured lines (see formulaLineRects): restyling the formula itself would
 * either clip a tall matrix to the line box or change the line's layout.
 * Display formulas are block boxes and take the highlight in CSS instead.
 */
function InlineHighlight({
  target,
  firstLineRef,
  leaving,
}: {
  target: Element
  firstLineRef: RefObject<HTMLSpanElement | null>
  leaving: boolean
}) {
  const [lines, setLines] = useState<FormulaLineRect[]>(() => formulaLineRects(target))
  useEffect(() => {
    let frame = 0
    const update = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => setLines(formulaLineRects(target)))
    }
    window.addEventListener('scroll', update, true)
    window.addEventListener('resize', update)
    return () => {
      cancelAnimationFrame(frame)
      window.removeEventListener('scroll', update, true)
      window.removeEventListener('resize', update)
    }
  }, [target])
  return createPortal(
    <>
      {lines.map((line, index) => (
        <span
          key={index}
          ref={index === 0 ? firstLineRef : undefined}
          aria-hidden="true"
          data-formula-highlight=""
          data-leaving={leaving ? '' : undefined}
          className="formula-copy-highlight"
          style={{
            left: line.left,
            top: line.top,
            width: line.right - line.left,
            height: line.bottom - line.top,
          }}
        />
      ))}
    </>,
    document.body
  )
}

/**
 * A plain left click, a tap, or Enter/Space on a focused display formula
 * copies a rendered formula's LaTeX. A drag that selects text, a modifier
 * key, or a click on a link or control inside the formula does not; the
 * browser's own context menu and long-press are left alone.
 */
export function FormulaClickCopy({ scopeRef }: { scopeRef: RefObject<HTMLElement | null> }) {
  const { t } = useTranslation()
  const [feedback, setFeedback] = useState<Feedback | null>(null)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const highlightedRef = useRef<Element | null>(null)
  const firstLineRef = useRef<HTMLSpanElement | null>(null)
  const hint = t('Click to copy LaTeX')

  const clearHighlight = useCallback(() => {
    highlightedRef.current?.removeAttribute(SELECTED_ATTRIBUTE)
    highlightedRef.current = null
  }, [])

  const report = useCallback(
    (outcome: Outcome, target: Element) => {
      if (timerRef.current) clearTimeout(timerRef.current)
      clearHighlight()
      target.setAttribute(SELECTED_ATTRIBUTE, '')
      highlightedRef.current = target
      setFeedback(current => ({
        outcome,
        target,
        anchor: { current: target instanceof HTMLElement ? target : null },
        id: (current?.id ?? 0) + 1,
        leaving: false,
      }))
      timerRef.current = setTimeout(() => {
        // Fade out like an equation reference's target, then unmount.
        clearHighlight()
        setFeedback(current => (current ? { ...current, leaving: true } : current))
        timerRef.current = setTimeout(() => {
          timerRef.current = null
          setFeedback(null)
        }, FORMULA_FADE_OUT_MS)
      }, FORMULA_FEEDBACK_MS)
    },
    [clearHighlight]
  )

  useEffect(
    () => () => {
      if (timerRef.current) clearTimeout(timerRef.current)
      clearHighlight()
    },
    [clearHighlight]
  )

  useEffect(() => {
    bodyNode(FORMULA_HINT_ID, noop).textContent = hint
  }, [hint])

  useEffect(() => {
    const scope = scopeRef.current
    if (!scope) return
    formulaLiveRegion()
    let press: { x: number; y: number } | null = null

    const copy = (formula: Element) => {
      const source = formulaSource(formula)
      if (!source) return false
      const target = formulaHighlightTarget(formula)
      // Started inside the click or key handler so it keeps that user activation.
      void Promise.resolve()
        .then(() => copyText(source))
        .then(
          () => report('copied', target),
          () => report('failed', target)
        )
      return true
    }
    const onPointerDown = (event: PointerEvent) => {
      press = event.button === 0 ? { x: event.clientX, y: event.clientY } : null
    }
    const onClick = (event: MouseEvent) => {
      const start = press
      press = null
      if (event.button !== 0) return
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
      if (!(event.target instanceof Element)) return
      const control = event.target.closest(INTERACTIVE)
      if (control && scope.contains(control)) return
      const formula = formulaRootFor(event.target, scope)
      if (!formula) return
      if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) > DRAG_SLOP_PX) {
        return
      }
      const selection = window.getSelection()
      if (selection && !selection.isCollapsed) return
      copy(formula)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Enter' && event.key !== ' ') return
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
      const block = event.target
      if (!(block instanceof Element) || !block.matches('[data-formula-block]')) return
      const formula = formulaRootFor(block, scope)
      if (formula && copy(formula)) event.preventDefault()
    }

    describeInlineFormulas(scope)
    const observer =
      typeof MutationObserver === 'undefined'
        ? null
        : new MutationObserver(() => describeInlineFormulas(scope))
    observer?.observe(scope, { childList: true, subtree: true })
    scope.addEventListener('pointerdown', onPointerDown)
    scope.addEventListener('click', onClick)
    scope.addEventListener('keydown', onKeyDown)
    return () => {
      observer?.disconnect()
      scope.removeEventListener('pointerdown', onPointerDown)
      scope.removeEventListener('click', onClick)
      scope.removeEventListener('keydown', onKeyDown)
    }
  }, [scopeRef, report])

  const feedbackText = feedback
    ? feedback.outcome === 'copied'
      ? t('Copied LaTeX')
      : t('Could not copy LaTeX')
    : ''
  const feedbackId = feedback?.id
  useEffect(() => {
    if (!feedbackText) return
    const region = formulaLiveRegion()
    region.textContent = feedbackText
    // Emptied afterwards, so the same outcome next time is announced again.
    return () => {
      if (region.textContent === feedbackText) region.textContent = ''
    }
  }, [feedbackText, feedbackId])

  // The label sits above the measured box when there is one, else above the formula.
  const labelAnchor = useMemo<RefObject<HTMLElement | null>>(
    () => ({
      get current() {
        return firstLineRef.current ?? feedback?.anchor.current ?? null
      },
    }),
    [feedback]
  )

  if (!feedback?.anchor.current) return null
  const inline = !feedback.target.matches('[data-formula-block]')
  return (
    <>
      {inline ? (
        <InlineHighlight
          key={feedback.id}
          target={feedback.target}
          firstLineRef={firstLineRef}
          leaving={feedback.leaving}
        />
      ) : null}
      {feedback.leaving ? null : (
        <TooltipLayer
          key={`label-${feedback.id}`}
          // Above the measured box, so a tall inline formula is not covered by its own label.
          anchorRef={inline ? labelAnchor : feedback.anchor}
          id={`formula-copy-feedback-${feedback.id}`}
          label={feedbackText}
          side="top"
          onMount={noop}
        />
      )}
    </>
  )
}
