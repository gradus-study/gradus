// Modified by the Gradus project, 2026.
'use client'

import { useState, type MouseEvent } from 'react'
import Link from 'next/link'
import { useTranslation } from 'react-i18next'
import { FileDown, MoreHorizontal, Pin, PinOff, Paperclip } from 'lucide-react'
import Tooltip from '@/shared/ui/Tooltip'
import { useMenuPopover } from '@/shared/ui/useMenuPopover'
import { FeatureCrumb, InstanceCrumb } from '@/components/layout/LocationCrumbs'
import { useShelfFeature } from '@/components/sidebar/PageBar'
import type { NotePage, NoteSummary } from '@/lib/notes-api'

export type NoteSaveStatus = 'Saved' | 'Saving…' | 'Unsaved changes' | 'Save failed'

function Crumb({
  page,
  onNavigate,
}: {
  page: Pick<NoteSummary, 'id' | 'title'>
  onNavigate: (event: MouseEvent<HTMLAnchorElement>, id: string) => void
}) {
  const { t } = useTranslation()
  return (
    <Link
      href={`/co-writer/${page.id}`}
      className="dt-note-crumb"
      onClick={event => onNavigate(event, page.id)}
    >
      <span className="truncate">{page.title || t('Untitled')}</span>
    </Link>
  )
}

export default function NoteTopBar({
  page,
  pages,
  status,
  busy,
  embedded,
  onNavigate,
  onOpenPage,
  onMetadata,
  onExport,
  onAttach,
}: {
  page: NotePage | null
  pages: NoteSummary[]
  status: NoteSaveStatus
  busy: boolean
  embedded: boolean
  onNavigate: (event: MouseEvent<HTMLAnchorElement>, id: string) => void
  /** Opens another page from the page switcher, saving this one first. */
  onOpenPage: (id: string) => void
  onMetadata: (patch: Partial<NotePage>) => void
  onExport: (format: 'md' | 'docx') => void
  onAttach: () => void
}) {
  const { t } = useTranslation()
  const feature = useShelfFeature('/co-writer')
  const [open, setOpenState] = useState(false)
  const setOpen = (value: boolean | ((current: boolean) => boolean)) => {
    const next = typeof value === 'function' ? value(open) : value
    setOpenState(next)
  }
  const menu = useMenuPopover<HTMLDivElement>(open, setOpen)
  const byId = new Map(pages.map(p => [p.id, p]))
  const ancestors: NoteSummary[] = []
  for (
    let parent = page?.parent_id ? byId.get(page.parent_id) : undefined, guard = 0;
    parent && guard < 12;
    parent = parent.parent_id ? byId.get(parent.parent_id) : undefined, guard++
  )
    ancestors.unshift(parent)
  // Deep pages keep their first and last ancestor; the middle folds away.
  const shown = ancestors.length > 2 ? [ancestors[0], null, ancestors.at(-1)!] : ancestors
  return (
    <header className="dt-note-topbar">
      <nav className="dt-note-breadcrumb" aria-label={t('Breadcrumb')}>
        {!embedded && feature && (
          <span className="dt-note-feature">
            <FeatureCrumb section={feature.section} page={feature.page} />
          </span>
        )}
        {shown.map((ancestor, i) => (
          <span key={ancestor?.id ?? `gap-${i}`} className="contents">
            {(i > 0 || (!embedded && feature)) && (
              <span aria-hidden className="dt-crumb-sep">
                /
              </span>
            )}
            {ancestor ? (
              <Crumb page={ancestor} onNavigate={onNavigate} />
            ) : (
              <span className="dt-note-crumb is-gap">…</span>
            )}
          </span>
        ))}
        {page && (
          <span className="dt-note-current" aria-current="page">
            <InstanceCrumb
              label={page.title || t('Untitled')}
              separator={shown.length > 0 || (!embedded && Boolean(feature))}
              menuLabel={t('All notes')}
              currentId={page.id}
              load={async () =>
                [...pages]
                  .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0))
                  .map(entry => ({
                    id: entry.id,
                    label: entry.title || t('Untitled'),
                    updatedAt: entry.updated_at,
                  }))
              }
              onSelect={item => onOpenPage(item.id)}
              all={embedded ? undefined : { label: t('All notes'), href: '/co-writer' }}
            />
            {page.pinned && <Pin size={11} className="shrink-0 opacity-50" aria-label={t('Pinned note')} />}
          </span>
        )}
      </nav>
      <span
        className={`dt-note-status ${status === 'Save failed' ? 'is-error' : ''} ${status === 'Saved' ? 'is-idle' : ''}`}
        role="status"
      >
        {t(status)}
      </span>
      <div ref={menu} className="relative">
        <Tooltip label={t('More')} side="bottom" suppressed={open}>
          <button
            className="dt-note-icon-button"
            aria-label={t('More note actions')}
            aria-haspopup="menu"
            aria-expanded={open}
            disabled={!page}
            onClick={() => setOpen(!open)}
          >
            <MoreHorizontal size={16} strokeWidth={1.7} />
          </button>
        </Tooltip>
        {open && page && (
          <div className="dt-popover dt-note-page-menu" role="menu">
            <button
              role="menuitem"
              className="dt-menu-item"
              disabled={busy}
              onClick={() => {
                setOpen(false)
                onMetadata({ pinned: !page.pinned })
              }}
            >
              {page.pinned ? <PinOff size={14} /> : <Pin size={14} />}
              {t(page.pinned ? 'Unpin' : 'Pin to top')}
            </button>
            {page.parent_id && (
              <button role="menuitem" className="dt-menu-item" disabled={busy} onClick={() => {
                setOpen(false)
                onMetadata({ parent_id: null })
              }}>
                {t('Move to top level')}
              </button>
            )}
            <button role="menuitem" className="dt-menu-item" disabled={busy} onClick={() => {
              setOpen(false)
              onAttach()
            }}>
              <Paperclip size={14} />
              {t('Attach file')}
            </button>
            <div className="dt-menu-divider" />
            <button
              role="menuitem"
              className="dt-menu-item"
              disabled={busy}
              onClick={() => {
                setOpen(false)
                onExport('md')
              }}
            >
              <FileDown size={14} />
              {t('Export Markdown')}
            </button>
            <button
              role="menuitem"
              className="dt-menu-item"
              disabled={busy}
              onClick={() => {
                setOpen(false)
                onExport('docx')
              }}
            >
              <FileDown size={14} />
              <span className="flex-1">{t('Export Word')}</span>
            </button>
          </div>
        )}
      </div>
    </header>
  )
}
