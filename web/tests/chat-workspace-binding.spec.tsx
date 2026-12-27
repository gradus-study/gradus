// Modified by the Gradus project, 2026.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ChatWorkspaceRegistration } from '@/lib/workspaces-api'
import WorkspaceSettingsSection from '@/features/settings/sections/WorkspaceSettingsSection'
import { initI18n } from '@/i18n/init'
import { invalidateAuthStatusCache } from '@/lib/auth'
import { invalidateClientCache } from '@/core/client-cache'
import { installBrowserDatabase } from './helpers/browser-database'
import { jsonResponse, stubFetch, type RecordedFetch } from './helpers/boundary'

initI18n('en')

const workspace: ChatWorkspaceRegistration = {
  workspace_id: 'ws_a',
  kind: 'workspace',
  follows_root: true,
  display_name: 'Algebra',
  path: '/materials/algebra',
  archived: false,
  status: 'ready',
  error: '',
  created_at: '',
}

let recorded: RecordedFetch[] = []
let onMigrateRequest: ((request: RecordedFetch) => Response | Promise<Response>) | null = null

beforeEach(() => {
  vi.clearAllMocks()
  invalidateClientCache('')
  invalidateAuthStatusCache()
  installBrowserDatabase()
  window.history.replaceState(null, '', '/chat')
  onMigrateRequest = null

  const stub = stubFetch(async (request) => {
    if (request.pathname === '/api/auth/status') {
      return jsonResponse({ enabled: true, authenticated: true, user_id: 'u1' })
    }
    if (request.pathname === '/api/settings/workspace/registrations' && request.method === 'GET') {
      return jsonResponse({ root: '/root', workspaces: [workspace] })
    }
    if (request.pathname === '/api/settings/workspace/registrations' && request.method === 'POST') {
      return jsonResponse({ workspace })
    }
    if (
      request.pathname.startsWith('/api/settings/workspace/registrations/') &&
      request.method === 'PATCH'
    ) {
      return jsonResponse({ workspace })
    }
    if (
      request.pathname === '/api/settings/workspace/registrations/migrate-root' ||
      request.pathname.endsWith('/migrate')
    ) {
      if (onMigrateRequest) return onMigrateRequest(request)
      return jsonResponse({ root: '/new-root', workspaces: [workspace] })
    }
    if (request.pathname === '/api/settings/workspace/resources') {
      return jsonResponse({ skills: [], mcp: [], knowledge_bases: [] })
    }
    return undefined
  })
  recorded = stub.calls
})

afterEach(() => {
  vi.unstubAllGlobals()
  cleanup()
})

const saveCalls = () =>
  recorded.filter(
    (call) =>
      (call.pathname === '/api/settings/workspace/registrations' && call.method === 'POST') ||
      (call.pathname.startsWith('/api/settings/workspace/registrations/') && call.method === 'PATCH'),
  )
const migrateCalls = () =>
  recorded.filter(
    (call) =>
      call.pathname === '/api/settings/workspace/registrations/migrate-root' ||
      call.pathname.endsWith('/migrate'),
  )

it('creates managed folders and registers existing folders from settings', async () => {
  render(<WorkspaceSettingsSection />)
  await screen.findByText('/materials/algebra')
  fireEvent.click(screen.getByRole('button', { name: 'New workspace' }))
  fireEvent.change(screen.getByPlaceholderText('e.g. Probability'), {
    target: { value: 'Geometry' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Create workspace' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(1))
  expect(saveCalls()[0].method).toBe('POST')
  expect(saveCalls()[0].json()).toEqual({
    name: 'Geometry',
    resources: { skills: null, mcp: null, knowledge_bases: null },
  })
  await waitFor(() => expect(screen.queryByRole('button', { name: 'Create workspace' })).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: 'New workspace' }))
  fireEvent.change(screen.getByPlaceholderText('e.g. Probability'), {
    target: { value: 'Research' },
  })
  fireEvent.change(screen.getByPlaceholderText('Leave empty to create under root'), {
    target: { value: '/my/research' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Create workspace' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(2))
  expect(saveCalls()[1].method).toBe('POST')
  expect(saveCalls()[1].json()).toEqual({
    name: 'Research',
    path: '/my/research',
    resources: { skills: null, mcp: null, knowledge_bases: null },
  })
})

it('migrates the root through the explicit location action', async () => {
  render(<WorkspaceSettingsSection />)
  await screen.findByText('/materials/algebra')
  fireEvent.change(screen.getByLabelText('Workspace root folder'), {
    target: { value: '/new-root' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Migrate to new root' }))
  await waitFor(() => expect(migrateCalls()).toHaveLength(1))
  expect(migrateCalls()[0].pathname).toBe('/api/settings/workspace/registrations/migrate-root')
  expect(migrateCalls()[0].json()).toEqual({ path: '/new-root' })
})

it('renames and archives a workspace through its row actions', async () => {
  render(<WorkspaceSettingsSection />)
  await screen.findByText('Algebra')
  fireEvent.click(screen.getByRole('button', { name: 'Rename workspace' }))
  fireEvent.change(screen.getByLabelText('Workspace name'), { target: { value: 'Geometry' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(1))
  expect(saveCalls()[0].method).toBe('PATCH')
  expect(saveCalls()[0].pathname).toBe('/api/settings/workspace/registrations/ws_a')
  expect(saveCalls()[0].json()).toEqual({ name: 'Geometry' })
  await waitFor(() => expect(screen.queryByLabelText('Workspace name')).toBeNull())
  fireEvent.click(screen.getByRole('button', { name: 'Archive workspace' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(2))
  expect(saveCalls()[1].method).toBe('PATCH')
  expect(saveCalls()[1].pathname).toBe('/api/settings/workspace/registrations/ws_a')
  expect(saveCalls()[1].json()).toEqual({ archived: true })
})

it('keeps a failed migration form open with its destination and error', async () => {
  onMigrateRequest = () => jsonResponse({ detail: 'Destination already exists' }, 409)
  render(<WorkspaceSettingsSection />)
  await screen.findByText('Algebra')
  fireEvent.click(screen.getByRole('button', { name: 'Move folder' }))
  fireEvent.change(screen.getByLabelText('New storage folder'), { target: { value: '/existing' } })
  fireEvent.click(screen.getByRole('button', { name: 'Start migration' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Destination already exists')
  expect(screen.getByLabelText('New storage folder')).toHaveValue('/existing')
  expect(migrateCalls()).toHaveLength(1)
  expect(migrateCalls()[0].pathname).toBe('/api/settings/workspace/registrations/ws_a/migrate')
  expect(migrateCalls()[0].json()).toEqual({ path: '/existing' })
})

it('saves an explicit empty resource selection without changing other resource types', async () => {
  render(<WorkspaceSettingsSection />)
  fireEvent.click(await screen.findByRole('button', { name: 'Assigned resources' }))
  fireEvent.change(screen.getAllByRole('combobox')[0], { target: { value: 'selected' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  await waitFor(() => expect(saveCalls()).toHaveLength(1))
  expect(saveCalls()[0].method).toBe('PATCH')
  expect(saveCalls()[0].pathname).toBe('/api/settings/workspace/registrations/ws_a')
  expect(saveCalls()[0].json()).toEqual({
    resources: { skills: [], mcp: null, knowledge_bases: null },
  })
})
