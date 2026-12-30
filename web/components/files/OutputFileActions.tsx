// Modified by the Gradus project, 2026.
'use client'

import { useState } from 'react'
import { Copy, FolderOpen } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { apiFetch } from '@/core/http/client'
import { formatBytes } from '@/lib/doc-attachments'
import { ConfirmDialog } from '@/components/ui/ConfirmDialog'

interface GeneratedStorage {
  file_path: string
  file_bytes: number
  fingerprint: string
  can_reveal: boolean
}

async function request(path: string, init?: RequestInit) {
  const response = await apiFetch(path, init)
  const body = await response.json()
  if (!response.ok) throw new Error(body.detail || response.statusText)
  return body
}

export function OutputFileActions({ url }: { url: string; kind: 'generated' }) {
  const [removed, setRemoved] = useState(false)
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [storage, setStorage] = useState<GeneratedStorage | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  // 只对当前应用发布的工作区文件提供管理操作。
  const asset = URL.canParse(url, 'http://workspace.local')
    ? new URL(url, 'http://workspace.local')
    : null
  const path = asset?.pathname ?? ''
  const query = new URLSearchParams(asset?.search ?? '')
  for (const key of ['dt_workspace', 'workspace', 'skill_workspace']) query.delete(key)
  const suffix = query.size ? `?${query}` : ''
  const endpoint = (action: string) => `${path}/${action}${suffix}`
  const supported =
    url.startsWith('/files/') &&
    /^\/files\/workspace-items\/ws_[0-9a-f]{32}\/wsi_[0-9a-f]{32}$/.test(path)
  if (!supported) return null

  async function load(): Promise<GeneratedStorage | null> {
    setBusy(true)
    setError('')
    try {
      const result = await request(endpoint('file-storage'))
      setStorage(result)
      return result
    } catch (cause) {
      setError(cause instanceof Error ? t(cause.message) : t('Unable to load file storage.'))
      return null
    } finally {
      setBusy(false)
    }
  }

  async function clean() {
    if (!storage) return
    setBusy(true)
    setError('')
    try {
      await request(endpoint('remove-generated-output'), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ fingerprint: storage.fingerprint }),
      })
      setRemoved(true)
      setMessage(t('Workspace file removed. The chat attachment is still available.'))
    } catch (cause) {
      setError(cause instanceof Error ? t(cause.message) : t('Unable to remove generated file.'))
    } finally {
      setConfirm(false)
      setBusy(false)
    }
  }

  const buttonClass =
    'rounded-md border border-[var(--border)] px-2 py-1 text-[12px] hover:bg-[var(--background)] disabled:opacity-40'
  return (
    <div className="mt-2 text-[12px]">
      <button
        type="button"
        aria-expanded={open}
        className={`${buttonClass} inline-flex items-center gap-1`}
        onClick={() => {
          setOpen(!open)
          if (!open) void load()
        }}
      >
        <FolderOpen size={14} />
        {t('Output files')}
      </button>
      {open ? (
        <div className="mt-2 space-y-2 rounded-lg border border-[var(--border)] p-3">
          {busy && !storage ? <p role="status">{t('Loading file storage…')}</p> : null}
          {error ? (
            <p role="alert" className="text-red-600">
              {error}
            </p>
          ) : null}
          {message ? <p role="status">{message}</p> : null}
          {storage ? (
            <>
              <label className="block">
                {t('Saved file path')} · {formatBytes(storage.file_bytes)}
                <input
                  aria-label={t('Saved file path')}
                  readOnly
                  value={storage.file_path}
                  className="mt-1 w-full rounded border border-[var(--border)] bg-[var(--background)] p-2 font-mono text-[11px]"
                />
              </label>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={`${buttonClass} inline-flex items-center gap-1`}
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(storage.file_path)
                      setMessage(t('File path copied.'))
                    } catch {
                      setError(t('Copy failed. Select and copy the path above.'))
                    }
                  }}
                >
                  <Copy size={12} />
                  {t('Copy file path')}
                </button>
                {storage.can_reveal && !removed ? (
                  <button
                    type="button"
                    disabled={busy}
                    className={buttonClass}
                    onClick={async () => {
                      setBusy(true)
                      setError('')
                      try {
                        await request(endpoint('reveal-generated-output'), { method: 'POST' })
                      } catch {
                        setError(t('Unable to reveal this file.'))
                      } finally {
                        setBusy(false)
                      }
                    }}
                  >
                    {t('Show in file manager')}
                  </button>
                ) : null}
              </div>
              <p className="text-[var(--muted-foreground)]">
                {t('Removing the workspace copy keeps the chat attachment available.')}
              </p>
              {!removed && (
                <button
                  type="button"
                  disabled={busy}
                  className={buttonClass}
                  onClick={async () => {
                    setMessage('')
                    setConfirm(true)
                  }}
                >
                  {t('Remove workspace file')}
                </button>
              )}
            </>
          ) : !busy ? (
            <button type="button" className={buttonClass} onClick={() => void load()}>
              {t('Retry')}
            </button>
          ) : null}
        </div>
      ) : null}
      <ConfirmDialog
        open={confirm}
        title={t('Remove generated file?')}
        confirmLabel={t('Remove workspace file')}
        tone="danger"
        busy={busy}
        onCancel={() => setConfirm(false)}
        onConfirm={() => void clean()}
      >
        <p>
          {t(
            'Remove the original generated file from the workspace? The chat attachment stays available.'
          )}
        </p>
      </ConfirmDialog>
    </div>
  )
}
