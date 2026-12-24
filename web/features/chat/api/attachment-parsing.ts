// MIT-licensed project file (not derived from DeepTutor sources).
import { parseTurnEvent } from '@/contracts/parse/turn-event'
import { apiFetch } from '@/shared/api/client'
import type { SchemaAttachmentParseStatus } from '@/contracts/generated/api'
import {
  parsingEvent,
  type AttachmentProcessingItem,
} from '@/features/chat/selectors/attachment-processing'

/** The current state; null if the server does not know this attachment (any more). */
export async function getAttachmentParsing(
  item: AttachmentProcessingItem,
  signal?: AbortSignal
): Promise<AttachmentProcessingItem | null> {
  if (!item.sessionId) return null
  const response = await apiFetch(
    `/files/attachments/${encodeURIComponent(item.sessionId)}/${encodeURIComponent(item.attachmentId)}/parse`,
    { signal }
  )
  if (response.status === 404) return null
  if (!response.ok) throw new Error('parse status unavailable')
  const status: SchemaAttachmentParseStatus = await response.json()
  return {
    ...item,
    unknown: undefined,
    phase: status.state,
    requestId: status.request_id,
    filename: status.filename,
    detail: status.failure?.message ?? '',
    failureCode: status.failure?.code,
    retryable: status.failure?.retryable ?? false,
    unreadPages: status.unread_pages?.length || undefined,
    savedToLibrary: status.saved_to_library || undefined,
  }
}

export async function retryAttachmentParsing(
  item: AttachmentProcessingItem,
  onProgress: (next: AttachmentProcessingItem) => void
): Promise<void> {
  if (!item.sessionId || !item.requestId || !item.turnId) throw new Error('missing attempt')
  const response = await apiFetch(
    `/files/attachments/${encodeURIComponent(item.sessionId)}/${encodeURIComponent(item.attachmentId)}/parse/retry`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        request_id: crypto.randomUUID(),
        retry_of: item.requestId,
        turn_id: item.turnId,
      }),
    }
  )
  if (!response.ok || !response.body) throw new Error('retry unavailable')
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  const emit = (line: string) => {
    if (!line.trim()) return
    const parsed = parseTurnEvent(line)
    if (!parsed.ok || parsed.value.type !== 'progress') throw new Error('invalid parse event')
    const event = parsed.value
    const next = parsingEvent({
      ...event,
      content: event.content ?? '',
      metadata: event.metadata ?? {},
      source: event.source ?? '',
      stage: event.stage ?? '',
    })
    if (next) onProgress(next)
  }
  try {
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      const lines = buffer.split('\n')
      buffer = lines.pop() ?? ''
      for (const line of lines) emit(line)
      if (done) break
    }
    emit(buffer)
  } finally {
    reader.releaseLock()
  }
}
