// Modified by the Gradus project, 2026.
/** Product grouping only. Existing URLs and persisted records remain authoritative. */
import type { SessionSummary } from '@/lib/session-api'
import { sessionRoute } from '@/lib/mastery-session'
export type NavigationCategory = 'home' | 'learning' | 'resources' | 'personalization'
/** Account-level places: the same in every workspace. */
export const PERSONALIZATION_ROOTS = [
  '/personalization',
  '/agents',
  '/space/personas',
  '/space/skills',
  '/space/mcp',
] as const
const under = (pathname: string, root: string) => pathname === root || pathname.startsWith(`${root}/`)
export function categoryForPath(pathname: string): NavigationCategory {
  if (PERSONALIZATION_ROOTS.some(root => under(pathname, root))) return 'personalization'
  if (
    pathname === '/learning' ||
    pathname.startsWith('/learning/')
  )
    return 'learning'
  if (['/space', '/knowledge-bases'].some(root => under(pathname, root)))
    return 'resources'
  return 'home'
}
export function isLearningSession(session: SessionSummary): boolean {
  return categoryForPath(sessionRoute(session).split('?')[0]) === 'learning'
}
export function isNavigationTargetActive(
  href: string,
  pathname: string,
  search: URLSearchParams
): boolean {
  const target = new URL(href, 'http://localhost')
  return (
    (pathname === target.pathname || pathname.startsWith(`${target.pathname}/`)) &&
    [...target.searchParams].every(
      ([key, value]) => search.get(key) === value
    )
  )
}
