// Modified by the Gradus project, 2026.
import type { StreamEvent } from '@/features/chat/model/protocol'

export type AttachmentProcessingPhase = 'pending' | 'parsing' | 'parsed' | 'failed'

export interface AttachmentProcessingItem {
  attachmentId: string
  filename: string
  phase: AttachmentProcessingPhase
  detail: string
  requestId?: string
  sessionId?: string
  turnId?: string
  retryable?: boolean
  failureCode?: string
  /** Pages without readable text in a document that was otherwise read. */
  unreadPages?: number
  /** The student has a copy of this file in their own library. */
  savedToLibrary?: boolean
  /** Nothing is known here; the server has to be asked before anything is shown. */
  unknown?: boolean
}

interface MessageWithEvents {
  role: string
  events?: StreamEvent[]
  attachments?: Array<{ id?: string; type?: string; filename?: string; mime_type?: string }>
}

const PHASES = new Set<AttachmentProcessingPhase>(['pending', 'parsing', 'parsed', 'failed'])

export function parsingEvent(event: StreamEvent): AttachmentProcessingItem | null {
  if (event.type !== 'progress' || event.source !== 'attachment_parsing') {
    return null
  }
  const phase = String(event.metadata.phase || event.stage || '')
  if (!PHASES.has(phase as AttachmentProcessingPhase)) return null
  const attachmentId = String(event.metadata.attachment_id || '')
  const filename = String(event.metadata.filename || 'PDF attachment')
  const failure = event.metadata.failure as Record<string, unknown> | undefined
  const unread = event.metadata.unread_pages
  return {
    attachmentId: attachmentId || filename,
    filename,
    phase: phase as AttachmentProcessingPhase,
    detail: typeof failure?.message === 'string' ? failure.message : event.content.trim(),
    ...(typeof event.metadata.request_id === 'string'
      ? { requestId: event.metadata.request_id }
      : {}),
    ...(event.session_id ? { sessionId: event.session_id } : {}),
    ...(event.turn_id ? { turnId: event.turn_id } : {}),
    ...(failure
      ? {
          retryable: failure.retryable === true,
          failureCode: typeof failure.code === 'string' ? failure.code : undefined,
        }
      : {}),
    ...(Array.isArray(unread) && unread.length ? { unreadPages: unread.length } : {}),
    ...(event.metadata.saved_to_library === true ? { savedToLibrary: true } : {}),
  }
}

/**
 * Return the latest truthful parser state for every PDF in the latest turn.
 * Persist all four states after the turn settles, including completed attachments.
 */
export function selectAttachmentProcessing(
  messages: MessageWithEvents[],
  isStreaming: boolean,
  sessionId?: string | null
): AttachmentProcessingItem[] {
  const userIndex = messages.findLastIndex(message => message.role === 'user')
  const assistantIndex = messages.findLastIndex(message => message.role === 'assistant')
  const latest = assistantIndex > userIndex ? messages[assistantIndex] : null
  if (!latest && !isStreaming) return []

  const byAttachment = new Map<string, AttachmentProcessingItem>()
  for (const event of latest?.events ?? []) {
    const item = parsingEvent(event)
    if (item) byAttachment.set(item.attachmentId, item)
  }
  const items = [...byAttachment.values()]
  // Until the first event about it, a sent PDF is waiting to be read.
  if (isStreaming && userIndex >= 0) {
    const reported = new Set(items.flatMap(item => [item.attachmentId, item.filename]))
    for (const { id, filename = '', mime_type } of messages[userIndex].attachments ?? []) {
      if (mime_type !== 'application/pdf' && !filename.toLowerCase().endsWith('.pdf')) continue
      if (reported.has(id ?? filename)) continue
      items.push({ attachmentId: id ?? filename, filename, phase: 'pending', detail: '' })
    }
  }
  // A conversation that was loaded comes without the events of its turns.
  if (!isStreaming && sessionId && userIndex >= 0) {
    for (const { id, type, filename = '' } of messages[userIndex].attachments ?? []) {
      if (!id || type === 'image' || byAttachment.has(id)) continue
      const unknown: AttachmentProcessingItem = {
        attachmentId: id,
        filename,
        phase: 'pending',
        detail: '',
        sessionId,
        unknown: true,
      }
      items.push(unknown)
    }
  }
  return items
}
