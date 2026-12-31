// Modified by the Gradus project, 2026.
import { scopedUrl } from '@/core/workspace'
import { beginOpeningChatRoute, clearOpeningChatRoute } from '@/lib/chat-opening'

export * from '@/core/workspace'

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

/** Keep live conversation runtimes; use the router for other pages. */
export function navigateTask(path: string, push: (path: string) => void): void {
  beginOpeningChatRoute(path)
  try {
    if (moveWithinChat(scopedUrl(path))) return
    const result: unknown = push(scopedUrl(path))
    if (result && typeof (result as Promise<unknown>).catch === 'function') {
      void (result as Promise<unknown>).catch(() => {
        clearOpeningChatRoute(path)
      })
    }
  } catch (err) {
    clearOpeningChatRoute(path)
    throw err
  }
}
