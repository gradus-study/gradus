'use client'
// Modified by the Gradus project, 2026.

import Markdown from '@/components/common/MarkdownRenderer'
import { practiceMarkdown } from '@/lib/practice-content'
import { randomUuid } from '@/core/random-uuid'
import { useEffect, useRef, useState } from 'react'
import { usePracticeShortcuts } from '@/hooks/usePracticeShortcuts'
import { useTranslation } from 'react-i18next'
import { ArrowLeft, Check, Minus, X, Loader2 } from 'lucide-react'
import {
  PRACTICE_CARD_KIND_LABEL,
  practiceCardKind,
  type PracticeCardKind,
} from '@/lib/practice-question-type'
import {
  checkPracticeAnswer,
  getPracticeQuestion,
  PracticeRequestError,
  savePracticeReview,
  type PracticeQuestion,
  type PracticeRef,
  type PracticeRating,
} from '@/lib/practice-api'

/** What the summary needs from one finished card. */
export interface PracticeOutcome {
  question: string
  /** Null when the card never loaded, so the summary shows no type line. */
  kind: PracticeCardKind | null
  correct: boolean | null
}

interface PracticeResult extends PracticeOutcome {
  key: string
}

const RATINGS: { value: PracticeRating; label: string; description: string }[] = [
  { value: 'again', label: 'Again', description: 'Practice again this round' },
  { value: 'hard', label: 'Hard', description: 'I needed a hint' },
  { value: 'good', label: 'Mastered', description: 'Review in a few days' },
  { value: 'easy', label: 'Easy', description: 'I knew it confidently' },
]

export function PracticeSession({
  ids,
  questions,
  onClose,
  backLabel,
}: {
  ids?: number[]
  questions?: PracticeRef[]
  onClose: () => void
  backLabel?: string
}) {
  const [queue, setQueue] = useState<PracticeRef[]>(
    () => questions ?? (ids ?? []).map(id => ({ id }))
  )
  const [total] = useState(queue.length)
  const [skipped, setSkipped] = useState(0)
  const { t } = useTranslation()
  const [index, setIndex] = useState(0)
  const [saved, setSaved] = useState(0)
  const [saving, setSaving] = useState(false)
  const [nextDue, setNextDue] = useState<number | null>(null)
  const [results, setResults] = useState<PracticeResult[]>([])
  const dueDates = useRef(new Map<string, number>())
  const complete = index >= queue.length
  const correctCount = results.filter(result => result.correct === true).length

  // One row per question: answering a re-queued card again updates its row
  // rather than adding a duplicate; a skip fills a gap but never overwrites
  // an answer the learner actually checked.
  function record(item: PracticeRef, outcome: PracticeOutcome | null, overwrite = true) {
    const key = JSON.stringify([item.content_workspace_id, item.id])
    setResults(current => {
      const at = current.findIndex(result => result.key === key)
      if (!outcome) return at >= 0 ? current : [...current, { key, question: '', kind: null, correct: null }]
      const next = { key, ...outcome }
      if (at < 0) return [...current, next]
      return overwrite ? current.map((result, index) => (index === at ? next : result)) : current
    })
  }

  return (
    <section className="mx-auto max-w-3xl">
      <div className="mb-5 flex items-center justify-between gap-3">
        <button
          type="button"
          onClick={onClose}
          disabled={saving}
          className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground"
        >
          <ArrowLeft size={15} />
          {backLabel ?? t('Back to practice')}
        </button>
        <p className="text-xs text-muted-foreground" aria-live="polite">
          {t('{{count}} remaining', { count: total - saved - skipped })}
        </p>
      </div>
      <progress
        max={total || 1}
        value={saved}
        aria-label={t('Practice progress')}
        className="mb-6 h-1.5 w-full accent-primary"
      />
      {complete ? (
        <div className="rounded-2xl border border-border bg-card px-6 py-10">
          <div className="text-center">
            <h2 className="font-sans text-2xl font-semibold">{t('Practice complete')}</h2>
            <p className="mt-3 text-3xl font-semibold tabular-nums">
              {t('{{correct}} correct out of {{total}}', {
                correct: correctCount,
                total: results.length,
              })}
            </p>
            <p className="mt-2 text-sm text-muted-foreground">
              {t('{{count}} reviews saved. Your next review dates have been updated.', {
                count: saved,
              })}
            </p>
          </div>
          {results.length > 0 && (
            <ul aria-label={t('Per-question results')} className="mt-8 divide-y divide-border border-t border-border">
              {results.map((result, position) => (
                <li key={result.key} className="flex items-center gap-3 py-3 text-sm">
                  <span className="w-6 shrink-0 text-right text-xs tabular-nums text-muted-foreground">
                    {position + 1}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{result.question || t('Question')}</span>
                    {result.kind !== null && (
                      <span className="mt-0.5 block text-xs text-muted-foreground">
                        {t(PRACTICE_CARD_KIND_LABEL[result.kind])}
                      </span>
                    )}
                  </span>
                  {result.correct === true ? (
                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-success-surface px-2 py-0.5 text-xs font-medium text-success">
                      <Check size={12} aria-hidden />
                      {t('Correct')}
                    </span>
                  ) : result.correct === false ? (
                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-destructive/10 px-2 py-0.5 text-xs font-medium text-destructive">
                      <X size={12} aria-hidden />
                      {t('Incorrect')}
                    </span>
                  ) : (
                    <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-muted px-2 py-0.5 text-xs font-medium text-muted-foreground">
                      <Minus size={12} aria-hidden />
                      {t('Not checked')}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
          {skipped > 0 && (
            <p className="mt-4 text-sm text-muted-foreground">
              {t('{{count}} skipped questions remain due.', { count: skipped })}
            </p>
          )}
          {nextDue && (
            <p className="mt-1 text-xs text-muted-foreground">
              {t('Next review: {{date}}', { date: new Date(nextDue * 1000).toLocaleDateString() })}
            </p>
          )}
          <div className="mt-8 text-center">
            <button
              type="button"
              onClick={onClose}
              className="min-h-11 rounded-xl bg-primary px-5 text-sm text-primary-foreground"
            >
              {backLabel ?? t('Back to practice')}
            </button>
          </div>
        </div>
      ) : (
        <PracticeTurn
          key={`${index}:${queue[index].content_workspace_id}:${queue[index].id}`}
          id={queue[index].id}
          workspaceId={queue[index].content_workspace_id}
          onBusy={setSaving}
          onSaved={(due, rating, outcome) => {
            record(queue[index], outcome)
            if (rating === 'again') setQueue(current => [...current, current[index]])
            else setSaved(value => value + 1)
            if (due !== null) {
              dueDates.current.set(
                JSON.stringify([queue[index].content_workspace_id, queue[index].id]),
                due
              )
              setNextDue(Math.min(...dueDates.current.values()))
            }
            setIndex(value => value + 1)
          }}
          onSkip={outcome => {
            record(queue[index], outcome, false)
            setSkipped(value => value + 1)
            setIndex(value => value + 1)
          }}
        />
      )}
    </section>
  )
}

function PracticeTurn({
  id,
  workspaceId,
  onSaved,
  onSkip,
  onBusy,
}: {
  id: number
  workspaceId?: string
  onSaved: (due: number | null, rating: PracticeRating, outcome: PracticeOutcome) => void
  onSkip: (outcome: PracticeOutcome | null) => void
  onBusy: (busy: boolean) => void
}) {
  const { t } = useTranslation()
  const [question, setQuestion] = useState<PracticeQuestion | null>(null)
  const [answer, setAnswer] = useState('')
  const [revealed, setRevealed] = useState(false)
  const [correct, setCorrect] = useState<boolean | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [reload, setReload] = useState(0)
  const pending = useRef(false)
  const submission = useRef<{
    request_id: string
    version: number
    rating: PracticeRating
    answer: string
    self_report?: boolean
  } | null>(null)
  useEffect(() => {
    let active = true
    void getPracticeQuestion(id, workspaceId)
      .then(result => {
        if (active) setQuestion(result)
      })
      .catch(err => {
        if (active) setError(String(err.message || err))
      })
    return () => {
      active = false
    }
  }, [id, reload, workspaceId])
  async function reveal() {
    if (pending.current || !question) return
    pending.current = true
    setBusy(true)
    onBusy(true)
    setError('')
    try {
      const verdict = await checkPracticeAnswer(id, answer, workspaceId)
      setCorrect(verdict.correct)
      setRevealed(true)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      pending.current = false
      setBusy(false)
      onBusy(false)
    }
  }
  async function rate(rating: PracticeRating, selfReport = false) {
    if (pending.current || !question || conflict) return
    pending.current = true
    setBusy(true)
    onBusy(true)
    setError('')
    // Retrying a lost response must reuse its ID and exact payload.
    submission.current ??= {
      request_id: randomUuid(),
      version: question.state.version,
      rating,
      answer,
      self_report: selfReport,
    }
    try {
      const result = await savePracticeReview(id, submission.current, workspaceId)
      onSaved(result.due_at, result.rating, {
        question: entry?.question ?? '',
        kind: practiceCardKind(entry?.question_type, entry?.options),
        correct: selfReport ? null : correct,
      })
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      if (err instanceof PracticeRequestError && err.status === 409) setConflict(true)
    } finally {
      pending.current = false
      setBusy(false)
      onBusy(false)
    }
  }
  function reset() {
    setQuestion(null)
    setAnswer('')
    setRevealed(false)
    setCorrect(null)
    setError('')
    setConflict(false)
    submission.current = null
    setReload(value => value + 1)
  }
  function choose(key: string) {
    if (revealed || busy) return
    setAnswer(current =>
      multi
        ? (current.split(',').includes(key)
            ? current.split(',').filter(value => value !== key)
            : [...current.split(',').filter(Boolean), key]
          )
            .sort()
            .join(',')
        : key
    )
  }
  const entry = question?.entry
  const kind = practiceCardKind(entry?.question_type, entry?.options)
  const multi = kind === 'multi'
  const choices = Object.entries(entry?.options || {})
  const canGoNext = revealed && correct !== null && !busy && !conflict
  usePracticeShortcuts({
    optionCount: Math.min(choices.length, 4),
    onChoose: choices.length > 0 ? index => choose(choices[index][0]) : undefined,
    onCheck: revealed ? undefined : () => void reveal(),
    onNext: canGoNext ? () => void rate(correct ? 'good' : 'again') : undefined,
  })
  return (
    <div className="rounded-2xl border border-border bg-card p-5 sm:p-8">
      {error && (
        <div role="alert" className="mb-4 rounded-lg bg-destructive/5 p-3 text-sm text-destructive">
          <p>{error}</p>
          {(conflict || !entry) && (
            <button type="button" onClick={reset} className="mt-2 underline">
              {t('Reload question')}
            </button>
          )}
        </div>
      )}
      {!entry ? (
        <p role="status" className="py-8 text-sm text-muted-foreground">
          {t('Loading…')}
        </p>
      ) : (
        <>
          <div className="mb-4 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>{entry.material_title || t('Practice')}</span>
            {entry.categories?.map(tag => (
              <span key={tag.id} className="rounded-full bg-muted px-2 py-1">
                {tag.name}
              </span>
            ))}
          </div>
          <p className="mb-2 text-xs font-medium text-muted-foreground">
            {t(PRACTICE_CARD_KIND_LABEL[kind])}
          </p>
          <div className="text-base leading-relaxed">
            <Markdown
              learningTextSize={16}
              content={practiceMarkdown(entry.question)}
              allowHtml={false}
              className="[overflow-wrap:anywhere] [&_pre]:max-w-full [&_pre]:overflow-x-auto"
            />
          </div>
          {multi && (
            <p className="mt-3 text-xs text-muted-foreground">{t('Select all correct answers')}</p>
          )}
          {choices.length > 0 ? (
            <fieldset disabled={revealed || busy} className="mt-6 grid gap-2">
              <legend className="sr-only">{t('Your answer')}</legend>
              {choices.map(([key, text], position) => {
                const selected = multi ? answer.split(',').includes(key) : answer === key
                return (
                  <label
                    key={key}
                    className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 text-sm ${selected ? 'border-primary bg-primary/5' : 'border-border hover:bg-muted/40'}`}
                  >
                    <input
                      type={multi ? 'checkbox' : 'radio'}
                      name={`practice-${id}`}
                      checked={selected}
                      value={key}
                      onChange={() => choose(key)}
                      className="mt-1 accent-primary"
                    />
                    {position < 4 && (
                      <span
                        aria-hidden
                        className="mt-0.5 inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-md border border-border text-[11px] font-semibold tabular-nums text-muted-foreground"
                      >
                        {position + 1}
                      </span>
                    )}
                    <span className="font-semibold">{key}</span>
                    <div className="min-w-0">
                      <Markdown learningTextSize={16} content={practiceMarkdown(text)} allowHtml={false} />
                    </div>
                  </label>
                )
              })}
              {choices.length > 0 && choices.length <= 4 && !revealed && (
                <p className="text-xs text-muted-foreground">
                  {t('Press 1–4 to choose an answer, Enter to check.')}
                </p>
              )}
            </fieldset>
          ) : (
            <label className="mt-6 block text-sm font-medium">
              {t('Your answer')}
              <textarea
                value={answer}
                onChange={event => setAnswer(event.target.value)}
                disabled={revealed || busy}
                maxLength={20000}
                rows={5}
                placeholder={t('Try recalling the answer before revealing it.')}
                className="mt-2 block w-full resize-y rounded-xl border border-border bg-background p-3 font-normal outline-hidden focus:border-primary"
              />
            </label>
          )}
          {!revealed ? (
            <div className="mt-5 flex flex-wrap items-center gap-3">
              <button
                type="button"
                disabled={busy}
                onClick={() => void reveal()}
                className="inline-flex min-h-11 items-center rounded-xl bg-primary px-4 text-sm text-primary-foreground disabled:opacity-50"
              >
                {busy ? t('Checking…') : t('Check and reveal answer')}
              </button>
              <button
                type="button"
                disabled={busy || conflict}
                onClick={() => void rate('good', true)}
                className="inline-flex min-h-11 items-center rounded-xl border border-border px-4 text-sm hover:bg-muted"
              >
                {t('I have mastered this')}
              </button>
              <button
                type="button"
                onClick={() =>
                  onSkip(
                    entry
                      ? { question: entry.question, kind, correct: null }
                      : null
                  )
                }
                disabled={busy}
                className="inline-flex min-h-11 items-center text-sm text-muted-foreground hover:underline"
              >
                {t('Skip for now')}
              </button>
            </div>
          ) : (
            <div className="mt-6 space-y-5">
              <div className="rounded-xl bg-muted/50 p-4">
                <p className="mb-3 text-sm font-semibold">
                  {correct === null
                    ? t('Compare your answer with the reference')
                    : correct
                      ? t('Correct')
                      : t('Needs another try')}
                </p>
                <div className="text-sm">
                  <Markdown
                    learningTextSize={16}
                    content={
                      entry.correct_answer ||
                      t(
                        'No reference answer was saved. Use the original source to check your work.'
                      )
                    }
                  />
                  {entry.explanation && (
                    <div className="mt-3 border-t border-border pt-3">
                      <Markdown learningTextSize={16} content={entry.explanation} />
                    </div>
                  )}
                </div>
              </div>
              {correct !== null ? (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-4">
                    <p className="text-xs text-muted-foreground">
                      {correct
                        ? t(
                            'Mastered questions leave this round and return when your next review is due.'
                          )
                        : t('Practice again this round')}
                    </p>
                    <button
                      type="button"
                      disabled={busy || conflict}
                      onClick={() => void rate(correct ? 'good' : 'again')}
                      className="min-h-11 rounded-xl bg-primary px-5 text-sm font-medium text-primary-foreground disabled:opacity-40"
                    >
                      {correct ? t('Mastered · Next question') : t('Practice again')}
                    </button>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {t('Press Enter for the next question.')}
                  </p>
                </>
              ) : (
                <div>
                  <h3 className="text-sm font-medium">{t('How well did you remember?')}</h3>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {t(
                      'Mastered questions leave this round and return when your next review is due.'
                    )}
                  </p>
                  <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {RATINGS.map(rating => (
                      <button
                        key={rating.value}
                        aria-label={`${t(rating.label)} ${t(rating.description)}`}
                        type="button"
                        disabled={
                          busy ||
                          conflict ||
                          (!!submission.current && submission.current.rating !== rating.value)
                        }
                        onClick={() => void rate(rating.value)}
                        className="min-h-11 rounded-xl border border-border p-3 text-left transition hover:border-primary hover:bg-primary/5 disabled:cursor-not-allowed disabled:opacity-35"
                      >
                        <span className="block text-sm font-semibold">{t(rating.label)}</span>
                        <span className="mt-1 block text-xs text-muted-foreground">
                          {t(rating.description)}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {busy && (
                <p role="status" className="flex items-center gap-2 text-sm">
                  <Loader2 size={15} className="animate-spin" />
                  {t('Saving review…')}
                </p>
              )}
            </div>
          )}
        </>
      )}
    </div>
  )
}
