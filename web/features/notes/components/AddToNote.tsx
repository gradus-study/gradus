// Modified by the Gradus project, 2026.
'use client'

import Link from 'next/link'
import { useState } from 'react'
import { FilePlus2, Pin } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { IconButton } from '@/shared/ui/IconButton'
import { useMenuPopover } from '@/shared/ui/useMenuPopover'
import { listNotes, createNote, noteRequest, type NoteSummary } from '@/lib/notes-api'
import { notifyCoWriterChanged } from '@/lib/co-writer-events'
import { presentationToMarkdown } from '@/core/answer/presentation/to-markdown'

const safeSourceLink = (url: string) => /^(https?:\/\/|\/(?!\/))/i.test(url)

export default function AddToNote({
  title,
  markdown,
  sourceUrl = '',
  sourceId = '',
}: {
  title: string
  markdown: string
  sourceUrl?: string
  sourceId?: string
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [pages, setPages] = useState<NoteSummary[] | null>(null)
  const [target, setTarget] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const root = useMenuPopover<HTMLDivElement>(open, setOpen)
  const save = async (id: string) => {
    setTarget(id)
    setBusy(true)
    setError('')
    try {
      let noteId = id
      if (!noteId) {
        noteId = target || (await createNote(title)).id
        setTarget(noteId)
      }
      // Notes are plain Markdown: directives become Markdown and the source link is written in the reader's language.
      const body = presentationToMarkdown(markdown)
      const link = safeSourceLink(sourceUrl) ? `\n\n[${t('Source conversation')}](${sourceUrl})` : ''
      await noteRequest(`/${noteId}/clips`, { title, markdown: body + link, source_url: '', source_id: sourceId })
      setTarget(noteId)
      setSaved(true)
      notifyCoWriterChanged()
      setOpen(false)
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
    } finally {
      setBusy(false)
    }
  }
  const toggle = async () => {
    if (!pages) {
      try {
        const result = await listNotes()
        setPages([...result.documents].sort((a, b) => Number(b.pinned) - Number(a.pinned) || (b.updated_at ?? 0) - (a.updated_at ?? 0)))
      } catch (err) {
        setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
      }
    }
    setOpen(value => !value)
  }
  return (
    <div className="relative" ref={root}>
      <IconButton
        label={t('Save to note')}
        icon={<FilePlus2 size={16} strokeWidth={1.7} />}
        size="sm"
        tooltipSuppressed={open}
        aria-haspopup="menu"
        aria-expanded={open}
        disabled={!markdown.trim()}
        onClick={() => void toggle()}
      />
      {saved && target && !open && (
        <Link className="dt-popover right-0 z-50 w-max px-2 py-1 text-xs" href={`/co-writer/${target}`}>{t('Open note')}</Link>
      )}
      {open && (
        <div className="dt-popover right-0 z-50 w-64" role="menu" aria-label={t('Target note')}>
          <button role="menuitem" className="dt-menu-item" disabled={busy} onClick={() => void save(target)}>
            <FilePlus2 size={14} />{t('New note')}
          </button>
          <div className="dt-menu-divider" />
          {pages?.map(note => (
            <button key={note.id} role="menuitem" className="dt-menu-item" disabled={busy} onClick={() => void save(note.id)}>
              {note.pinned && <Pin size={13} />}
              <span className="truncate">{note.title || t('Untitled')}</span>
            </button>
          ))}
          {error && <p role="alert" className="px-2 py-1 text-xs text-[var(--destructive)]">{error}</p>}
        </div>
      )}
    </div>
  )
}
