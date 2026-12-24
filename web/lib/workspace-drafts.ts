// Modified by the Gradus project, 2026.
import { activeWorkspaceId } from './workspace-scope'
import { fetchAuthStatus } from './auth'
import { pageAccount, recoveryPrincipal } from './recovery-principal'

export type DraftAttachment = {
  filename: string
  mimeType?: string
  type?: string
  size?: number
  /** A quoted passage. */
  text?: string
  /** An upload that was still running; only the page that started it can go on with it. */
  uploadKey?: string
  /** An uploaded file, by its id on the server. */
  stored?: { id: string; expiresAt?: number }
  /** A file that the conversation already has. */
  sent?: { id: string; url: string }
  /** The whole file, in drafts of older pages. Read only. */
  base64?: string
}

export type WorkspaceDraft = {
  text: string
  attachments: DraftAttachment[]
}

export type WorkspaceDraftLocation = {
  workspaceId: string
  pathname: string
  /** Null until this page has learned whose it is. */
  account: string | null
}

/**
 * Snapshot the scope a composer is writing into. Callers capture this at
 * typing time: by the time a deferred save or an unmount cleanup runs, the
 * URL may already point at the destination page, and the draft would land
 * under the wrong key. The same goes for the account: another tab may have
 * signed someone else in by then.
 */
export function currentWorkspaceDraftLocation(): WorkspaceDraftLocation {
  return {
    workspaceId: activeWorkspaceId(),
    pathname: window.location.pathname,
    account: pageAccount(),
  }
}

async function key({ workspaceId, pathname, account }: WorkspaceDraftLocation): Promise<string> {
  const status = await fetchAuthStatus()
  // Offline, the owner is the account that this page last saw.
  const known = status ? null : recoveryPrincipal()
  const owner = known?.startsWith('user:') ? known.slice(5) : status?.authenticated && status.user_id
  if (!owner) throw new Error('Account identity is unavailable for saving drafts.')
  if (account && account !== `user:${owner}`)
    throw new Error('Another account has signed in since this draft was written.')
  return `${owner}:${workspaceId}:${pathname}`
}

async function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('deeptutor-workspace-drafts', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('drafts')
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error)
  })
}

export async function saveWorkspaceDraft(
  draft: WorkspaceDraft,
  location = currentWorkspaceDraftLocation()
): Promise<void> {
  const draftKey = await key(location)
  const db = await database()
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction('drafts', 'readwrite')
      const store = tx.objectStore('drafts')
      if (draft.text || draft.attachments.length) store.put(draft, draftKey)
      else store.delete(draftKey)
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error)
      tx.onabort = () => reject(tx.error)
    })
  } finally {
    db.close()
  }
}

export async function readWorkspaceDraft(
  location = currentWorkspaceDraftLocation()
): Promise<WorkspaceDraft | undefined> {
  const draftKey = await key(location)
  const db = await database()
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction('drafts', 'readonly')
      const store = tx.objectStore('drafts')
      const request = store.get(draftKey)
      tx.oncomplete = () => resolve(request.result)
      tx.onerror = () => reject(tx.error)
      tx.onabort = () => reject(tx.error)
    })
  } finally {
    db.close()
  }
}

/** Move the current unsent message with an explicit composer assignment. */
export async function transferWorkspaceDraft(destination: string): Promise<void> {
  const source = currentWorkspaceDraftLocation()
  if (source.workspaceId === destination) return
  const target = { ...source, workspaceId: destination, pathname: '/chat' }
  const draft = await readWorkspaceDraft(source)
  if (!draft || (!draft.text && !draft.attachments.length)) return
  const prior = await readWorkspaceDraft(target)
  await saveWorkspaceDraft(
    {
      text: [prior?.text, draft.text].filter(Boolean).join('\n\n'),
      attachments: [...(prior?.attachments || []), ...draft.attachments],
    },
    target
  )
  await saveWorkspaceDraft({ text: '', attachments: [] }, source)
}
