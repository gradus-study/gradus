// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/lib/workspace-scope.ts.
/** Compatibility helpers for the retired workspace selector. */

/** Retained for callers that clear old browser state; no scope is persisted. */
export function rememberWorkspaceId(workspaceId: string): void {
  void workspaceId
}

/** The workspace a URL names explicitly, or null when it names none. */
export function workspaceIdOf(search: URLSearchParams): string | null {
  void search
  return null
}

export function activeWorkspaceId(): string {
  return ''
}

export function scopedUrl(path: string, _workspaceId = activeWorkspaceId()): string {
  if (path.startsWith('//')) return path
  const absolute = /^https?:\/\//.test(path)
  if (!path.startsWith('/') && !absolute) return path
  const origin = typeof window === 'undefined' ? 'http://workspace.local' : window.location.origin
  const url = new URL(path, origin)
  if (url.origin !== origin) return path
  url.searchParams.delete('dt_workspace')
  url.searchParams.delete('workspace')
  url.searchParams.delete('skill_workspace')
  return absolute ? url.toString() : `${url.pathname}${url.search}${url.hash}`
}
