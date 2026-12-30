// Modified by the Gradus project, 2026.
import { activeWorkspaceId, scopedUrl, workspaceIdOf } from '@/core/workspace'
import { beginOpeningChatRoute, clearOpeningChatRoute } from '@/lib/chat-opening'

export * from '@/core/workspace'

let navigate: ((path: string) => void) | undefined
let navigationVersion = 0

/** Installed by the root navigation bridge; callers need no router singleton. */
export function registerWorkspaceNavigator(push: (path: string) => void): () => void {
  navigate = push
  return () => { if (navigate === push) navigate = undefined }
}

export async function selectWorkspace(
  workspaceId: string,
  destination = '/learning',
  options?: { beforeNavigate?: () => Promise<void> }
): Promise<void> {
  if (workspaceId) {
    throw new Error('Explicit content workspaces are no longer supported.')
  }
  const version = ++navigationVersion
  const pending: Promise<void>[] = []
  window.dispatchEvent(new CustomEvent('deeptutor:before-workspace-switch', { detail: pending }))
  try {
    await Promise.all(pending)
    if (version !== navigationVersion) return
    await options?.beforeNavigate?.()
  } catch {
    const { notify } = await import('./notifications')
    const { default: i18n } = await import('i18next')
    notify(i18n.t('Could not save the draft. Free browser storage before switching workspaces.'), { tone: 'error' })
    window.dispatchEvent(new CustomEvent('deeptutor:workspace-switch-error'))
    return
  }
  if (version !== navigationVersion) return
  // Next owns navigation. The workspace layout resets only scoped runtimes;
  // the document, account settings and loaded assets stay in place.
  const url = new URL(scopedUrl(destination, workspaceId), window.location.origin)
  navigate?.(`${url.pathname}${url.search}${url.hash}`)
}

const CHAT_PATH = /^\/chat(?:\/[^/]+)?\/?$/

/**
 * Move between conversations by changing the address alone; false when the
 * chat page is not open or not the target, and the router has to navigate.
 *
 * The conversation routes render nothing, so the router's request brings no
 * content. After a deployment it does harm: the answer names another build,
 * and Next then reloads the whole page under the learner's click.
 */
export function moveWithinChat(path: string, mode: 'push' | 'replace' = 'push'): boolean {
  const target = new URL(path, window.location.origin)
  if (!CHAT_PATH.test(window.location.pathname) || !CHAT_PATH.test(target.pathname)) return false
  const url = `${target.pathname}${target.search}${target.hash}`
  const { pathname, search, hash } = window.location
  if (url === `${pathname}${search}${hash}`) return true
  // Next patches both: its hooks and the back button follow the new address.
  if (mode === 'push') window.history.pushState(null, '', url)
  else window.history.replaceState(null, '', url)
  return true
}

/** Keep live runtimes when staying in one store; reset them before crossing stores. */
export function navigateTask(path: string, push: (path: string) => void): void {
  beginOpeningChatRoute(path)
  const url = new URL(path, window.location.origin)
  const target = workspaceIdOf(url.searchParams)
  try {
    if (target === null || target === activeWorkspaceId()) {
      if (moveWithinChat(scopedUrl(path))) return
      const result: unknown = push(scopedUrl(path))
      if (result && typeof (result as Promise<unknown>).catch === 'function') {
        void (result as Promise<unknown>).catch(() => {
          clearOpeningChatRoute(path)
        })
      }
    } else {
      void selectWorkspace(target, path).catch(() => {
        clearOpeningChatRoute(path)
      })
    }
  } catch (err) {
    clearOpeningChatRoute(path)
    throw err
  }
}
