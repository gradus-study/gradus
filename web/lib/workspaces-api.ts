// Modified by the Gradus project, 2026.
import { fetchList } from '@/core/http/try-again'
import { apiFetch, apiUrl } from '@/core/http/client'

export interface WorkspaceResources {
  skills: string[] | null
  mcp: string[] | null
  knowledge_bases: string[] | null
}
export const inheritedWorkspaceResources = (): WorkspaceResources => ({
  skills: null,
  mcp: null,
  knowledge_bases: null,
})

export interface WorkspaceResourceOption {
  id: string
  name: string
  description?: string
  source?: string
  provenance_label?: string
  available?: boolean
}
export type WorkspaceResourceCatalog = Record<keyof WorkspaceResources, WorkspaceResourceOption[]>

export function getWorkspaceResources(workspaceId = ''): Promise<WorkspaceResourceCatalog> {
  void workspaceId
  return request('/api/settings/resources', undefined, fetchList)
}

async function request<T>(
  url: string,
  init?: RequestInit,
  read: typeof fetchList = apiFetch
): Promise<T> {
  const response = await read(apiUrl(url), init)
  const payload = await response.json()
  if (!response.ok) throw new Error(payload.detail || `Request failed (${response.status})`)
  return payload as T
}
