// Modified by the Gradus project, 2026.
import { apiFetch, apiUrl } from '@/core/http/client'
import type { CoWriterDocument, CoWriterDocumentSummary } from '@/lib/co-writer-api'

export interface NotePage extends CoWriterDocument {
  revision: number
  parent_id: string | null
  icon: string
  cover: string
  pinned: boolean
}

export interface NoteSummary extends CoWriterDocumentSummary {
  parent_id: string | null
  icon: string
  cover?: string
  pinned: boolean
  revision: number
}

export async function noteRequest<T>(
  path: string,
  body?: unknown,
  method = 'POST',
): Promise<T> {
  const response = await apiFetch(
    apiUrl(`/api/documents${path}`),
    body === undefined
      ? { cache: 'no-store' }
      : {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        },
  )
  if (!response.ok) {
    const detail = await response.json().catch(() => null)
    const error = new Error(detail?.detail || `Request failed (${response.status})`)
    Object.assign(error, { status: response.status })
    throw error
  }
  return response.json()
}

export const getNote = (id: string) => noteRequest<NotePage>(`/${id}`)
export const listNotes = () => noteRequest<{ documents: NoteSummary[] }>('')
export const saveNote = (
  id: string,
  patch: Partial<
    Pick<NotePage, 'title' | 'content' | 'parent_id' | 'icon' | 'cover' | 'pinned'>
  > & { expected_revision: number },
) => noteRequest<NotePage>(`/${id}`, patch, 'PUT')
export const createNote = (
  title = '',
  parent_id: string | null = null,
  content = '',
) => noteRequest<NotePage>('', { title, parent_id, content })
