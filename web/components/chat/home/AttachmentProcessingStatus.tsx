'use client'
// Modified by the Gradus project, 2026.

import { CheckCircle2, FileText, LoaderCircle, TriangleAlert } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useEffect, useState } from 'react'
import {
  getAttachmentParsing,
  retryAttachmentParsing,
} from '@/features/chat/api/attachment-parsing'
import type {
  AttachmentProcessingItem,
  AttachmentProcessingPhase,
} from '@/features/chat/selectors/attachment-processing'

// Sent by the server (READER_BUSY in services/rag/attachments.py) when the file never got its turn.
const READER_BUSY = 'Many files are being read right now. Please try again later.'

const POLL_MS = 500
const MAX_POLL_MS = 30_000
/** Recognition in the library takes minutes to hours. */
const LIBRARY_POLL_MS = 3_000
const MAX_LIBRARY_POLL_MS = 120_000
/** About three minutes without an answer. */
const MAX_POLL_FAILURES = 10

function isRunning(item: AttachmentProcessingItem): boolean {
  return item.phase === 'pending' || item.phase === 'parsing'
}

/** The library recognizes its copy; the turn does not wait for that. */
function isReadByLibrary(item: AttachmentProcessingItem): boolean {
  return isRunning(item) && Boolean(item.savedToLibrary)
}

function phaseLabel(phase: AttachmentProcessingPhase, t: (key: string) => string): string {
  switch (phase) {
    case 'pending':
      return t('Waiting to parse')
    case 'parsing':
      return t('Document parser is processing')
    case 'parsed':
      return t('Document parsed')
    case 'failed':
      return t('Document parsing failed')
  }
}

function PhaseIcon({
  phase,
  incomplete,
}: {
  phase: AttachmentProcessingPhase
  incomplete: boolean
}) {
  if (phase === 'parsed' && !incomplete) {
    return <CheckCircle2 className="h-3.5 w-3.5 text-[var(--success)]" />
  }
  if (phase === 'failed' || incomplete) {
    return <TriangleAlert className="h-3.5 w-3.5 text-[var(--warning)]" />
  }
  return <LoaderCircle className="h-3.5 w-3.5 animate-spin text-[var(--primary)]" />
}

export default function AttachmentProcessingStatus({
  items,
}: {
  items: AttachmentProcessingItem[]
}) {
  const { t } = useTranslation()
  const [updates, setUpdates] = useState<Record<string, AttachmentProcessingItem>>({})
  const [busy, setBusy] = useState<Record<string, boolean>>({})
  const [errors, setErrors] = useState<Record<string, boolean>>({})
  // Raised to look at the server's state again after a retry stream was refused or cut off.
  const [round, setRound] = useState(0)
  // The list is made anew with every piece of the answer, mostly with the same content.
  const followed = JSON.stringify(items.filter(item => item.sessionId && (item.requestId || item.unknown)))
  useEffect(() => {
    const abort = new AbortController()
    const timers = new Set<ReturnType<typeof setTimeout>>()
    // Asked again when the page is looked at or the connection is back.
    const paused = new Set<() => void>()
    async function poll(item: AttachmentProcessingItem, failures = 0, waits = 0) {
      if (document.hidden) {
        paused.add(() => void poll(item, 0, waits))
        return
      }
      let delay = POLL_MS
      let failed = failures
      try {
        const current = await getAttachmentParsing(item, abort.signal)
        if (abort.signal.aborted) return
        // An old conversation speaks only of a file that is still waited for or cannot be searched.
        const nothingToSay =
          item.unknown && !waits && (!current?.savedToLibrary || current.phase === 'parsed')
        if (!current || nothingToSay) {
          // Nothing will report on this file any more, so an older "being read" must not stay.
          setUpdates(value =>
            item.unknown || isRunning(value[item.attachmentId] ?? item)
              ? { ...value, [item.attachmentId]: { ...item, unknown: true } }
              : value
          )
          return
        }
        setUpdates(value => ({ ...value, [item.attachmentId]: current }))
        if (!current.retryable) setErrors(value => ({ ...value, [item.attachmentId]: false }))
        if (!isRunning(current)) return
        failed = 0
        if (isReadByLibrary(current)) {
          delay = Math.min(LIBRARY_POLL_MS * 1.5 ** waits, MAX_LIBRARY_POLL_MS)
          waits += 1
        }
      } catch {
        // The last known state remains visible meanwhile.
        failed += 1
        if (abort.signal.aborted) return
        if (failed > MAX_POLL_FAILURES) {
          paused.add(() => void poll(item, 0, waits))
          return
        }
        delay = Math.min(POLL_MS * 2 ** failed, MAX_POLL_MS)
      }
      const timer = setTimeout(() => {
        timers.delete(timer)
        void poll(item, failed, waits)
      }, delay)
      timers.add(timer)
    }
    const resume = () => {
      if (document.hidden) return
      const waiting = [...paused]
      paused.clear()
      for (const ask of waiting) ask()
    }
    document.addEventListener('visibilitychange', resume)
    window.addEventListener('online', resume)
    for (const item of JSON.parse(followed) as AttachmentProcessingItem[]) void poll(item)
    return () => {
      document.removeEventListener('visibilitychange', resume)
      window.removeEventListener('online', resume)
      abort.abort()
      timers.forEach(clearTimeout)
    }
  }, [followed, round])
  async function retry(item: AttachmentProcessingItem) {
    setBusy(value => ({ ...value, [item.attachmentId]: true }))
    setErrors(value => ({ ...value, [item.attachmentId]: false }))
    let last = item
    let started = false
    const show = (next: AttachmentProcessingItem) => {
      last = next
      setUpdates(value => ({ ...value, [item.attachmentId]: next }))
    }
    try {
      await retryAttachmentParsing(item, next => {
        started = true
        show(next)
      })
    } catch {
      // Refused, because the state here is old, or cut off while the server goes on.
    }
    if (!started || isRunning(last)) {
      try {
        const current = await getAttachmentParsing(item)
        if (current) show(current)
      } catch {
        // Polling asks again.
      }
      if (isRunning(last)) setRound(value => value + 1)
    }
    // Without this a retry that read nothing more would look as if the click did nothing.
    const before = item.unreadPages ?? 0
    const unchanged =
      last.phase === 'parsed' ? before > 0 && (last.unreadPages ?? 0) >= before : !started
    if (unchanged && !isRunning(last)) {
      setErrors(value => ({ ...value, [item.attachmentId]: true }))
    }
    setBusy(value => ({ ...value, [item.attachmentId]: false }))
  }
  const shown = items
    .map(original => updates[original.attachmentId] ?? original)
    // The reply itself says when a kept file could not be read; nothing is left to wait for here.
    .filter(item => !item.unknown && !(item.phase === 'failed' && item.savedToLibrary))
  if (!shown.length) return null

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={t('Attachment processing')}
      className="mx-3 mb-2 space-y-1 rounded-xl border border-[var(--border)]/70 bg-[var(--muted)]/30 px-3 py-2"
    >
      {shown.map(item => {
        const unreadPages = item.phase === 'parsed' ? (item.unreadPages ?? 0) : 0
        const readByLibrary = isReadByLibrary(item)
        const failureCode = item.phase === 'failed' ? item.failureCode : undefined
        const tooLong = failureCode === 'limit_exceeded'
        // The stored detail of a long file may name a button that does not exist.
        const hasDetails =
          item.phase === 'failed' && !tooLong && item.detail && item.detail !== READER_BUSY
        return (
          <div key={item.attachmentId} className="text-[11px]">
            <div className="flex min-w-0 items-center gap-2">
              <span className="shrink-0" aria-hidden="true">
                <PhaseIcon phase={item.phase} incomplete={unreadPages > 0} />
              </span>
              <FileText
                className="h-3.5 w-3.5 shrink-0 text-[var(--muted-foreground)]"
                aria-hidden="true"
              />
              <span className="min-w-0 flex-1 truncate font-medium text-[var(--foreground)]">
                {item.filename}
              </span>
              <span className="shrink-0 text-[var(--muted-foreground)]">
                {unreadPages > 0
                  ? t('{{count}} pages not read', { count: unreadPages })
                  : tooLong
                    ? t('Too long to recognize')
                    : readByLibrary
                      ? t('Recognizing the text')
                      : phaseLabel(item.phase, t)}
              </span>
              {(item.phase === 'failed' || unreadPages > 0) &&
              item.retryable &&
              item.requestId &&
              item.turnId &&
              item.sessionId ? (
                <button
                  type="button"
                  disabled={busy[item.attachmentId]}
                  onClick={() => void retry(item)}
                  className="min-h-6 rounded px-2 text-[var(--primary)] focus-visible:outline focus-visible:outline-2 disabled:opacity-50"
                >
                  {busy[item.attachmentId] ? t('Retrying parsing') : t('Retry parsing')}
                </button>
              ) : null}
            </div>
            {tooLong ? (
              <p className="ml-9 text-[var(--muted-foreground)]">
                {t(
                  'This file has more than 150 pages without text, such as scans or pictures. You can open it, but these pages were not recognized, so they cannot be searched. Send screenshots of the pages you are asking about.'
                )}
              </p>
            ) : null}
            {failureCode === 'dependency_unavailable' ? (
              <p className="ml-9 text-[var(--muted-foreground)]">
                {item.detail === READER_BUSY
                  ? t('Many files are being read right now. Please try again later.')
                  : t(
                      'The file could not be read this time. The file itself may be fine; please try again later.'
                    )}
              </p>
            ) : null}
            {failureCode === 'quota_exceeded' ? (
              <p className="ml-9 text-[var(--muted-foreground)]">
                {t(
                  'Text recognition is paused for now because the reading budget has run out. Please try again later.'
                )}
              </p>
            ) : null}
            {failureCode === 'invalid_document' ? (
              <p className="ml-9 text-[var(--muted-foreground)]">
                {t(
                  'This file could not be read. It may be damaged, password-protected or too large once unpacked. Save it again or split it, then add it again.'
                )}
              </p>
            ) : null}
            {errors[item.attachmentId] ? (
              <p role="alert" className="ml-9 text-[var(--warning)]">
                {t('Parsing retry unavailable. Try again later.')}
              </p>
            ) : null}
            {hasDetails ? (
              <details className="ml-9 mt-1 text-[var(--muted-foreground)]">
                <summary className="cursor-pointer select-none">{t('Failure details')}</summary>
                <p className="mt-1 break-words">{item.detail}</p>
              </details>
            ) : null}
          </div>
        )
      })}
    </div>
  )
}
