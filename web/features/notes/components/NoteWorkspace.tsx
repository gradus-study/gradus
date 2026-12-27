// Modified by the Gradus project, 2026.
'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { apiFetch, apiUrl } from '@/core/http/client'
import { MarkdownEditor } from '@/components/editor/MarkdownEditor'
import { browserStorage } from '@/shared/storage'
import { useAuthStatus } from '@/hooks/useAuthStatus'
import { exportCoWriterDocx } from '@/lib/co-writer-api'
import { notifyCoWriterChanged } from '@/lib/co-writer-events'
import {
  createNote,
  getNote,
  listNotes,
  noteRequest,
  saveNote,
  type NotePage,
  type NoteSummary,
} from '@/lib/notes-api'
import NotePageHead from './NotePageHead'
import NoteTopBar, { type NoteSaveStatus } from './NoteTopBar'
import './note-workspace.css'

export default function NoteWorkspace({
  docId,
  embedded = false,
}: {
  docId: string
  embedded?: boolean
}) {
  const { t } = useTranslation()
  const router = useRouter()
  const auth = useAuthStatus()
  const owner =
    auth.statusAvailable && !auth.loading ? (auth.enabled ? auth.userId : 'local') : null
  const draftKey = owner ? `deeptutor.notes.draft:${owner}:${docId}` : null
  const [page, setPage] = useState<NotePage | null>(null)
  const [pages, setPages] = useState<NoteSummary[]>([])
  const [error, setError] = useState('')
  const [conflict, setConflict] = useState(false)
  const [status, setStatus] = useState<NoteSaveStatus>('Saved')
  const [busy, setBusy] = useState(false)
  const [recovery, setRecovery] = useState<{ title: string; content: string } | null>(null)
  const [backlinks, setBacklinks] = useState<NoteSummary[]>([])
  const latest = useRef<NotePage | null>(null)
  const version = useRef(0)
  const savedVersion = useRef(0)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const inflight = useRef<Promise<void> | null>(null)
  const assetInput = useRef<HTMLInputElement | null>(null)

  const refreshPages = useCallback(() => {
    void listNotes()
      .then(result => setPages(result.documents))
      .catch(err => setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err)))
  }, [])

  const persistDraft = useCallback(() => {
    if (!draftKey || !latest.current) return
    browserStorage.writeRaw(
      'local',
      draftKey,
      JSON.stringify({
        title: latest.current.title,
        content: latest.current.content,
        revision: latest.current.revision,
      }),
    )
  }, [draftKey])

  const flush = useCallback(async () => {
    if (inflight.current) return inflight.current
    if (!latest.current || savedVersion.current === version.current) return
    const save = async () => {
      while (latest.current && savedVersion.current !== version.current) {
        const snapshot = latest.current
        const at = version.current
        setStatus('Saving…')
        const result = await saveNote(docId, {
          title: snapshot.title,
          content: snapshot.content,
          expected_revision: snapshot.revision,
        })
        // A response acknowledges only the snapshot sent, never later keystrokes.
        latest.current = version.current === at
          ? result
          : { ...latest.current, revision: result.revision }
        setPage(current => version.current === at
          ? result
          : current ? { ...current, revision: result.revision } : current)
        savedVersion.current = at
        if (savedVersion.current === version.current) {
          if (draftKey) browserStorage.removeRaw('local', draftKey)
          setStatus('Saved')
        } else {
          persistDraft()
        }
        setPages(current =>
          current.map(item =>
            item.id === docId
              ? {
                  ...item,
                  title: result.title,
                  preview: result.content.slice(0, 160),
                  revision: result.revision,
                }
              : item,
          ),
        )
        notifyCoWriterChanged()
      }
    }
    inflight.current = save()
    try {
      await inflight.current
      setError('')
      setConflict(false)
    } catch (err) {
      persistDraft()
      setStatus('Save failed')
      const isConflict = typeof err === 'object' && err !== null && 'status' in err && err.status === 409
      setConflict(isConflict)
      setError(isConflict ? t('This note was edited elsewhere. Reload to keep your changes as a draft.') : (err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err)))
      throw err
    } finally {
      inflight.current = null
    }
  }, [docId, draftKey, persistDraft, t])

  const changed = useCallback(
    (patch: Partial<Pick<NotePage, 'title' | 'content'>>) => {
      const current = latest.current
      if (!current) return
      // The editor also reports a page the workspace itself loaded (after
      // Reload). That is not an edit: saving or drafting it would overwrite
      // the reader's unsaved draft with the server's copy.
      const fields = Object.keys(patch) as (keyof typeof patch)[]
      if (fields.every(field => patch[field] === current[field])) return
      latest.current = { ...current, ...patch }
      setPage(current => (current ? { ...current, ...patch } : current))
      version.current += 1
      persistDraft()
      setStatus('Unsaved changes')
      if (timer.current) clearTimeout(timer.current)
      timer.current = setTimeout(() => void flush().catch(() => {}), 900)
    },
    [flush, persistDraft],
  )

  useEffect(() => {
    if (!draftKey) return
    let cancelled = false
    void getNote(docId)
      .then(document => {
        if (cancelled) return
        const raw = draftKey ? browserStorage.readRaw('local', draftKey) : null
        if (raw) {
          try {
            const draft = JSON.parse(raw) as {
              title?: string
              content?: string
              revision?: number
            }
            if (draft.revision === document.revision && typeof draft.content === 'string') {
              document = {
                ...document,
                title: draft.title ?? document.title,
                content: draft.content,
              }
              version.current += 1
            } else if (typeof draft.content === 'string') {
              setRecovery({ title: draft.title ?? document.title, content: draft.content })
            }
          } catch {
            /* Ignore malformed local recovery data. */
          }
        }
        latest.current = document
        setPage(document)
        if (version.current !== savedVersion.current) {
          setStatus('Unsaved changes')
          timer.current = setTimeout(() => void flush().catch(() => {}), 900)
        }
        refreshPages()
        void noteRequest<{ pages: NoteSummary[] }>(`/${docId}/backlinks`)
          .then(result => {
            if (!cancelled) setBacklinks(result.pages)
          })
          .catch(err => {
            if (!cancelled) setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
          })
      })
      .catch(err => {
        if (!cancelled) setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
      })
    return () => {
      cancelled = true
      if (timer.current) clearTimeout(timer.current)
    }
  }, [docId, draftKey, flush, refreshPages])

  useEffect(() => {
    const onUnload = (event: BeforeUnloadEvent) => {
      if (version.current === savedVersion.current) return
      event.preventDefault()
      event.returnValue = ''
    }
    const saveBeforeSwitch = (event: Event) => {
      ;(event as CustomEvent<Promise<void>[]>).detail.push(flush())
    }
    window.addEventListener('deeptutor:before-workspace-switch', saveBeforeSwitch)
    window.addEventListener('beforeunload', onUnload)
    return () => {
      window.removeEventListener('deeptutor:before-workspace-switch', saveBeforeSwitch)
      window.removeEventListener('beforeunload', onUnload)
    }
  }, [flush])

  const metadata = async (patch: Partial<NotePage>) => {
    if (!latest.current) return
    setBusy(true)
    try {
      await flush()
      const result = await saveNote(docId, {
        ...patch,
        expected_revision: latest.current.revision,
      })
      latest.current = result
      setPage(result)
      refreshPages()
      notifyCoWriterChanged()
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
    } finally {
      setBusy(false)
    }
  }

  const exportFile = async (format: 'md' | 'docx') => {
    try {
      await flush()
      const current = latest.current
      if (!current) return
      const blob =
        format === 'docx'
          ? await exportCoWriterDocx({ title: current.title, content: current.content })
          : new Blob([current.content], { type: 'text/markdown' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${current.title || 'Note'}.${format}`
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
    }
  }

  const uploadAsset = async (file?: File) => {
    if (!file) return
    setBusy(true)
    try {
      const body = new FormData()
      body.append('file', file)
      const response = await apiFetch(apiUrl(`/api/documents/${docId}/assets`), {
        method: 'POST',
        body,
      })
      const result = await response.json()
      if (!response.ok) throw new Error(result.detail || t('Upload failed'))
      if (typeof result.url !== 'string') throw new Error(t('Upload failed'))
      const label = file.name.replace(/[\r\n]/g, ' ').replace(/[\\[\]]/g, '\\$&')
      const link = `${file.type.startsWith('image/') ? '!' : ''}[${label}](<${result.url}>)`
      changed({ content: `${latest.current?.content || ''}\n\n${link}\n` })
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
    } finally {
      setBusy(false)
    }
  }

  const openPage = async (id: string) => {
    if (busy) return
    try {
      await flush()
      router.push(`/co-writer/${id}`)
    } catch {
      /* Keep the unsaved page visible. */
    }
  }
  const navigate = async (event: React.MouseEvent<HTMLAnchorElement>, id: string) => {
    if (
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.button !== 0 ||
      id === docId
    )
      return
    event.preventDefault()
    await openPage(id)
  }

  const recover = async () => {
    if (!recovery || busy) return
    setBusy(true)
    try {
      await flush()
      const document = await createNote(
        `${recovery.title} (${t('Recovered draft')})`,
        null,
        recovery.content,
      )
      if (draftKey) browserStorage.removeRaw('local', draftKey)
      setRecovery(null)
      refreshPages()
      router.push(`/co-writer/${document.id}`)
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
    } finally {
      setBusy(false)
    }
  }

  const reloadPage = async () => {
    setBusy(true)
    if (timer.current) clearTimeout(timer.current)
    try {
      // Drain the previous write before replacing its revision and local state.
      await inflight.current?.catch(() => {})
      const document = await getNote(docId)
      if (latest.current && version.current !== savedVersion.current) {
        setRecovery({ title: latest.current.title, content: latest.current.content })
      }
      latest.current = document
      version.current = 0
      savedVersion.current = 0
      setPage(document)
      setStatus('Saved')
      setError('')
      setConflict(false)
      refreshPages()
      const links = await noteRequest<{ pages: NoteSummary[] }>(`/${docId}/backlinks`)
      setBacklinks(links.pages)
    } catch (err) {
      setError(err instanceof Error ? err.message.replace(/^Error:\s*/, '') : String(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="dt-note-workspace">
      <NoteTopBar
        page={page}
        pages={pages}
        status={status}
        busy={busy}
        embedded={embedded}
        onNavigate={navigate}
        onOpenPage={id => void openPage(id)}
        onMetadata={patch => void metadata(patch)}
        onExport={format => void exportFile(format)}
        onAttach={() => assetInput.current?.click()}
      />
      {error && (
        <div role="alert" className="dt-note-banner is-error">
          {error}
          {!conflict && <button
            className="dt-note-button"
            disabled={busy}
            onClick={() => void (page ? flush() : reloadPage()).catch(() => {})}
          >
            {t('Retry')}
          </button>}
          <button className="dt-note-button" disabled={busy} onClick={() => void reloadPage()}>
            {t('Reload')}
          </button>
        </div>
      )}
      {recovery && (
        <div className="dt-note-banner">
          <span className="flex-1">{t('A local draft differs from this page.')}</span>
          <button className="dt-note-button" disabled={busy} onClick={() => void recover()}>
            {t('Save draft as a new note')}
          </button>
        </div>
      )}
      <main className="dt-note-main">
        {!page && !error && <p role="status">{t('Loading...')}</p>}
        {page && (
          <div className="dt-note-document">
            <NotePageHead
              page={page}
              disabled={busy}
              onTitle={title => changed({ title })}
            />
            <div className="dt-note-editor" inert={busy}>
              <MarkdownEditor
                key={docId}
                value={page.content}
                variant="panel"
                maxLength={600000}
                ariaLabel={t('Note content')}
                placeholder={t('Write your note in Markdown…')}
                onChange={content => changed({ content })}
              />
            </div>
            <input
              ref={assetInput}
              type="file"
              className="hidden"
              accept="image/png,image/jpeg,image/webp,image/gif,audio/mpeg,audio/wav,video/mp4,application/pdf"
              onChange={event => {
                const file = event.target.files?.[0]
                event.target.value = ''
                void uploadAsset(file)
              }}
            />
            {!!backlinks.length && (
              <section className="dt-note-backlinks" aria-label={t('Linked from')}>
                <h2>{t('Linked from')}</h2>
                {backlinks.map(item => (
                  <Link
                    key={item.id}
                    href={`/co-writer/${item.id}`}
                    onClick={event => void navigate(event, item.id)}
                  >
                    {item.title || t('Untitled')}
                  </Link>
                ))}
              </section>
            )}
          </div>
        )}
      </main>
    </div>
  )
}
