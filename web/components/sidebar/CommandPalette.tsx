// Modified by the Gradus project, 2026.
'use client'

import { CalendarDays } from 'lucide-react'

import { createPortal } from 'react-dom'
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from 'react'
import { useRouter } from 'next/navigation'
import { BookOpen, Columns3, CornerDownLeft, MessageCircle, PenLine, Search, Settings, Users, type LucideIcon } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { DASHBOARD_GROUPS, PERSONALIZATION_GROUPS, visibleGroups } from '@/components/space/dashboard-groups'
import { useCapabilityFilter } from '@/features/capabilities/useCapabilityCatalog'
import { KnowledgeCatalogSearch, type CatalogSearchHit } from '@/features/ui-layout/tm/knowledge/catalog-search'
import { useLearningIndex } from '@/hooks/useLearningIndex'
import { useInertBackground } from '@/hooks/useModalDialog'
import { readerPageRoute } from '@/lib/learning-routes'
import { allLearningActivity } from '@/lib/learning-dashboard'
import { navigateTask } from '@/lib/workspace-scope'
import type { SessionSummary } from '@/lib/session-api'
import { learningSurface } from '@/components/learning/surfaces'

interface PaletteItem {
  id: string
  label: string
  detail?: string
  icon: ReactNode
  run: () => void
}
interface PaletteGroup {
  title: string
  items: PaletteItem[]
}

const glyph = (Icon: LucideIcon) => <Icon size={16} strokeWidth={1.6} />
const includes = (text: string, query: string) => text.toLocaleLowerCase().includes(query)
const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])'
const BOOK_SEARCH_DEBOUNCE_MS = 250
/**
 * Whether a typed title is worth a catalogue request.
 *
 * One CJK character already says what a two-letter ASCII fragment does, so
 * the shorter threshold is kept for non-ASCII scripts; a single ASCII letter
 * would match almost every library instead.
 */
const bookQueryReady = (query: string) =>
  query.length > 0 && (query.length >= 2 || /[^\x00-\x7F]/.test(query))

/**
 * ⌘K: one field that finds anything the sidebar holds — places, conversations,
 * learning, books — and opens it. It reads the same sources as the
 * sidebar shelves (all client-cached), so opening it costs no extra round trip;
 * book titles are the one query-time search, debounced and cached per query.
 */
export function CommandPalette({
  open,
  onClose,
  categories,
  sessions,
  onSelectSession,
  onNewChat,
  resources: showResources = true,
}: {
  open: boolean
  onClose: () => void
  categories: readonly { id: string; label: string; icon: LucideIcon; href: string }[]
  sessions: SessionSummary[]
  onSelectSession?: (sessionId: string) => void | Promise<void>
  onNewChat: () => void
  /** List the resource and personalization pages (the /space dashboard's rows). */
  resources?: boolean
}) {
  const { t, i18n } = useTranslation()
  const router = useRouter()
  const zh = i18n.language.startsWith('zh')
  const available = useCapabilityFilter()
  const { sources } = useLearningIndex(open)
  const [query, setQuery] = useState('')
  const [activeIndex, setActiveIndex] = useState(0)
  const [bookResults, setBookResults] = useState<{ query: string; hits: CatalogSearchHit[] }>({
    query: '',
    hits: [],
  })
  const [pendingBookQuery, setPendingBookQuery] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const dialogRef = useRef<HTMLDivElement>(null)
  const restoreFocus = useRef<HTMLElement | null>(null)
  const bookCache = useRef(new Map<string, CatalogSearchHit[]>())
  const bookSequence = useRef(0)
  const bookRequest = useRef<AbortController | null>(null)
  /** The row the learner last pointed at, so a group arriving above it cannot move them. */
  const [activeItemId, setActiveItemId] = useState<string | null>(null)
  const searchLabelId = 'dt-palette-search-label'
  useInertBackground(dialogRef, open)

  // The shell mounts the palette per opening, so query and selection start fresh.
  useEffect(() => {
    if (!open) return
    restoreFocus.current = document.activeElement as HTMLElement | null
    requestAnimationFrame(() => inputRef.current?.focus())
    return () => restoreFocus.current?.focus?.()
  }, [open])

  // A search is only made once the query can identify a title. The previous
  // request is aborted on every keystroke and its sequence retired, so a slow
  // answer can never replace the rows of a newer query.
  useEffect(() => {
    const sequence = ++bookSequence.current
    bookRequest.current?.abort()
    bookRequest.current = null
    if (!open) return
    const trimmed = query.trim()
    if (!bookQueryReady(trimmed)) return
    const key = trimmed.toLocaleLowerCase()
    if (bookCache.current.has(key)) return
    const controller = new AbortController()
    bookRequest.current = controller
    const timer = window.setTimeout(() => {
      void KnowledgeCatalogSearch.books(trimmed, {
        limit: KnowledgeCatalogSearch.DEFAULT_LIMIT,
        signal: controller.signal,
      })
        .then((hits) => {
          if (sequence !== bookSequence.current || controller.signal.aborted) return
          bookCache.current.set(key, hits)
          setBookResults({ query: key, hits })
          setPendingBookQuery(current => (current === key ? null : current))
        })
        .catch(() => {
          // A failed lookup leaves the group empty; the other shelves stay.
          if (sequence !== bookSequence.current || controller.signal.aborted) return
          setBookResults({ query: key, hits: [] })
          setPendingBookQuery(current => (current === key ? null : current))
        })
    }, BOOK_SEARCH_DEBOUNCE_MS)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [open, query])

  const groups = useMemo<PaletteGroup[]>(() => {
    const go = (href: string) => () => navigateTask(href, router.push)
    const q = query.trim().toLocaleLowerCase()
    const places: PaletteItem[] = [
      { id: 'new-chat', label: t('navigation.newChat'), icon: glyph(PenLine), run: onNewChat },
      ...categories.map(item => ({ id: `category:${item.id}`, label: t(item.label), icon: glyph(item.icon), run: go(item.href) })),
      ...[
        { href: '/calendar', label: 'Calendar', icon: CalendarDays },
              { href: '/kanban', label: 'Task Board', icon: Columns3 },
        { href: '/co-writer', label: 'Notebook workspace', icon: PenLine },
      ]
        .map(item => ({ id: item.href, label: t(item.label), icon: glyph(item.icon), run: go(item.href) })),
      ...(showResources ? [
        { groups: DASHBOARD_GROUPS, detail: t('navigation.resources') },
        { groups: PERSONALIZATION_GROUPS, detail: t('navigation.personalization') },
      ] : []).flatMap(({ groups, detail }) =>
        visibleGroups(groups, available).flatMap(group =>
          group.items
            .map(row => ({
              id: `resource:${row.key}`,
              label: zh ? row.title.zh : row.title.en,
              detail,
              icon: glyph(row.icon),
              run: go(row.href),
            }))
        )
      ),
      { id: 'settings', label: t('Settings'), icon: glyph(Settings), run: go('/settings') },
    ]
    const conversations: PaletteItem[] = sessions
      .filter(
        session =>
          !session.preferences?.archived &&
          !session.preferences?.parent_session_id
      )
      .map(session => ({
        id: `session:${session.session_id}`,
        label: session.title || t('New conversation'),
        icon: glyph(MessageCircle),
        run: () => void (onSelectSession ? onSelectSession(session.session_id) : go(`/chat/${session.session_id}`)()),
      }))
    const learning: PaletteItem[] = allLearningActivity(sources).map(item => {
      const surface = learningSurface(item.kind)
      return {
        id: `learning:${item.key}`,
        label: item.title,
        detail: t(surface.title),
        icon: glyph(surface.icon),
        run: go(item.href),
      }
    })
    const books: PaletteItem[] =
      (bookResults.query === q ? bookResults.hits : []).map(book => ({
        id: `book:${book.id}`,
        label: book.title,
        detail: book.detail ?? undefined,
        icon: glyph(BookOpen),
        run: go(readerPageRoute(book.bookId)),
      }))
    const pick = (items: PaletteItem[], idle: number) =>
      q ? items.filter(item => includes(`${item.label} ${item.detail ?? ''}`, q)).slice(0, 6) : items.slice(0, idle)
    return [
      { title: t('navigation.jumpTo'), items: pick(places, 1 + categories.length + 2) },
      { title: t('Books'), items: books },
      { title: t('Conversations'), items: pick(conversations, 5) },
      { title: t('navigation.learning'), items: pick(learning, q ? 6 : 0) },
    ].filter(group => group.items.length > 0)
  }, [query, bookResults, categories, available, zh, sessions, sources, showResources, onSelectSession, onNewChat, router.push, t])

  const flat = groups.flatMap(group => group.items)
  // Groups can arrive while the learner is navigating (the Books group is
  // inserted above the conversations once its request settles). Follow the
  // row they chose by identity, not by the position it happened to have.
  const rememberedIndex = activeItemId
    ? flat.findIndex(item => item.id === activeItemId)
    : -1
  const current = rememberedIndex >= 0 ? rememberedIndex : Math.min(activeIndex, Math.max(0, flat.length - 1))
  const pendingBooks =
    Boolean(query.trim()) && pendingBookQuery === query.trim().toLocaleLowerCase()

  useEffect(() => {
    listRef.current?.querySelector(`[data-index="${current}"]`)?.scrollIntoView({ block: 'nearest' })
  }, [current])

  if (!open || typeof document === 'undefined') return null

  const run = (item: PaletteItem | undefined) => {
    if (!item) return
    onClose()
    item.run()
  }
  let index = -1
  // Tab cycles inside the palette, as it should for a modal dialog.
  const trapTab = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Tab') return
    const items = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])
    if (!items.length) return
    const first = items[0]
    const last = items[items.length - 1]
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault()
      first.focus()
    }
  }
  return createPortal(
    <div className="dt-palette-backdrop" onPointerDown={event => event.target === event.currentTarget && onClose()}>
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label={t('navigation.searchEverything')}
        className="dt-palette"
        onKeyDown={trapTab}
      >
        <div
          id={searchLabelId}
          className="px-4 pb-1 pt-3 text-[11.5px] font-medium text-[var(--muted-foreground)]"
        >
          {t('navigation.searchEverything')}
        </div>
        <div className="dt-palette-field">
          <Search size={17} strokeWidth={1.7} className="shrink-0 opacity-50" />
          <input
            ref={inputRef}
            value={query}
            role="combobox"
            aria-labelledby={searchLabelId}
            aria-expanded
            aria-controls="dt-palette-results"
            aria-activedescendant={flat[current] ? `dt-palette-${current}` : undefined}
            placeholder={t('navigation.searchEverything')}
            onChange={event => {
              const value = event.target.value
              const trimmed = value.trim()
              const key = trimmed.toLocaleLowerCase()
              // Retire any older request here rather than waiting for the
              // effect: a cache hit writes its rows during this event, and an
              // in-flight answer must not land between the two.
              bookSequence.current += 1
              bookRequest.current?.abort()
              bookRequest.current = null
              setActiveItemId(null)
              setQuery(value)
              setActiveIndex(0)
              if (!bookQueryReady(trimmed)) {
                setPendingBookQuery(null)
                return
              }
              const cached = bookCache.current.get(key)
              if (cached) {
                setPendingBookQuery(null)
                setBookResults({ query: key, hits: cached })
              } else {
                setPendingBookQuery(key)
              }
            }}
            onKeyDown={event => {
              if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                event.preventDefault()
                const step = event.key === 'ArrowDown' ? 1 : -1
                const nextIndex = (current + step + flat.length) % Math.max(1, flat.length)
                setActiveItemId(flat[nextIndex]?.id ?? null)
                setActiveIndex(nextIndex)
              } else if (event.key === 'Enter') {
                event.preventDefault()
                run(flat[current])
              } else if (event.key === 'Escape') {
                event.preventDefault()
                onClose()
              }
            }}
          />
        </div>
        <div ref={listRef} id="dt-palette-results" role="listbox" className="dt-palette-results">
          {groups.map(group => (
            <div key={group.title} role="group" aria-label={group.title}>
              <div className="dt-palette-group">{group.title}</div>
              {group.items.map(item => {
                index += 1
                const position = index
                return (
                  <div
                    key={item.id}
                    id={`dt-palette-${position}`}
                    data-index={position}
                    role="option"
                    aria-selected={position === current}
                    onPointerMove={() => {
                      if (position === current) return
                      setActiveItemId(item.id)
                      setActiveIndex(position)
                    }}
                    onClick={() => run(item)}
                    className="dt-palette-item"
                  >
                    <span className="dt-palette-icon">{item.icon}</span>
                    <span className="min-w-0 flex-1 truncate">{item.label}</span>
                    {item.detail && <span className="dt-palette-detail">{item.detail}</span>}
                    {position === current && <CornerDownLeft size={14} strokeWidth={1.8} className="shrink-0 opacity-50" />}
                  </div>
                )
              })}
            </div>
          ))}
          {!flat.length && !pendingBooks && (
            <p className="dt-palette-empty">{t('navigation.noResults')}</p>
          )}
        </div>
        <div className="dt-palette-hints" aria-hidden>
          <span><kbd>↑</kbd><kbd>↓</kbd> {t('navigation.paletteSelect')}</span>
          <span><kbd>↵</kbd> {t('navigation.paletteOpen')}</span>
          <span><kbd>esc</kbd> {t('navigation.paletteClose')}</span>
        </div>
      </div>
    </div>,
    document.body
  )
}
