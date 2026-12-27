// Modified by the Gradus project, 2026.
import React, { useEffect } from 'react'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { ServicePreviewPanel } from '@/components/settings/ServicePreviewPanel'
import { VoiceDiscoveryField } from '@/components/settings/VoiceDiscoveryField'
import { useSettings } from '@/features/settings/store/SettingsStore'
import type { Catalog } from '@/lib/model-catalog-types'
import { jsonResponse } from '@/tests/helpers/boundary'
import { renderWithSettings } from '@/tests/helpers/settings-shell'
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (s: string) => s }) }))
vi.mock('next/navigation', async importOriginal => ({
  ...(await importOriginal<typeof import('next/navigation')>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))
const profile = { id: 'p', name: 'Provider', binding: 'minimax', api_version: '', api_key: 'secret', base_url: 'https://example.test', models: [{ id: 'm', name: 'Model', model: 'test-model', voice: 'saved' }] }
function stream(events: object[]) {
  return new Response(new ReadableStream({ start(c) { for (const event of events) c.enqueue(new TextEncoder().encode(JSON.stringify(event) + '\n')); c.close() } }))
}
/** The server: settings come from ``catalog``; voice and preview requests go to ``service``. */
const server = {
  catalog: {} as Catalog,
  calls: [] as { pathname: string }[],
  service: vi.fn<(path: string, init: RequestInit) => Promise<Response>>(),
}
const serviceCall = (index: number) => server.service.mock.calls[index][1]
let settings: ReturnType<typeof useSettings>
function SettingsProbe() {
  const value = useSettings()
  useEffect(() => { settings = value }, [value])
  return null
}
const show = (ui: React.ReactElement) => renderWithSettings(<>{ui}<SettingsProbe /></>, server.calls)
beforeEach(() => {
  server.service.mockReset()
  server.calls = []
  server.catalog = { version: 1, connections: [], services: Object.fromEntries(['llm','task','embedding','search','tts','stt'].map(s => [s, { active_profile_id: 'old', active_model_id: 'old', profiles: [structuredClone(profile)] }])) } as unknown as Catalog
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const { pathname } = new URL(String(input), 'http://localhost')
    server.calls.push({ pathname })
    if (pathname === '/api/settings') return jsonResponse({ ui: { theme: 'light', language: 'en' }, catalog: server.catalog })
    if (pathname === '/api/system/status') return jsonResponse({})
    return server.service(pathname, init)
  }))
  URL.createObjectURL = vi.fn(() => 'blob:result')
  URL.revokeObjectURL = vi.fn()
})

it('loads live voices, preserves a saved ID and refreshes from the provider', async () => {
  server.service.mockImplementation(async () => jsonResponse({ status: 'ready', scope: 'account', voices: [{ id: 'live', label: 'Live voice' }] }))
  const update = vi.fn()
  await show(<VoiceDiscoveryField profileId="p" modelId="m" value="saved" update={update} disabled={false} />)
  await screen.findByRole('option', { name: 'Live voice' })
  expect(update).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('settings.voiceDiscovery.choose'), { target: { value: 'live' } })
  expect(update).toHaveBeenCalledWith('live')
  fireEvent.click(screen.getByText('Refresh'))
  await waitFor(() => expect(server.service).toHaveBeenCalledTimes(2))
  await screen.findByRole('option', { name: 'Live voice' })
})

it('ignores late voice results after switching models and retains manual entry', async () => {
  let resolve!: (v: Response) => void
  server.service.mockReturnValueOnce(new Promise(r => { resolve = r }))
  const update = vi.fn()
  await show(<VoiceDiscoveryField profileId="p" modelId="m" value="saved" update={update} disabled={false} />)
  await waitFor(() => expect(server.service).toHaveBeenCalledTimes(1))
  const signal = serviceCall(0).signal!
  // The saved model changes on the server and the settings are read again.
  server.catalog = structuredClone(server.catalog)
  server.catalog.services.tts.profiles[0].models[0].model = 'other'
  server.service.mockImplementation(async () => jsonResponse({ status: 'unsupported', voices: [], scope: 'none' }))
  await act(async () => { await settings.reloadSettings() })
  await screen.findByText('settings.voiceDiscovery.unsupported')
  expect(signal.aborted).toBe(true)
  await act(async () => resolve(jsonResponse({ status: 'ready', voices: [{ id: 'stale', label: 'Stale voice' }], scope: 'account' })))
  expect(screen.queryByRole('option', { name: 'Stale voice' })).toBeNull()
  fireEvent.click(screen.getByText('settings.voiceDiscovery.manual'))
  fireEvent.change(screen.getByLabelText('Voice ID'), { target: { value: 'manual-voice' } })
  fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
  await waitFor(() => expect(update).toHaveBeenCalledWith('manual-voice'))
})

it('distinguishes voice failure from an empty live list and allows retry', async () => {
  server.service
    .mockImplementationOnce(async () => new Response('', { status: 502 }))
    .mockImplementationOnce(async () => jsonResponse({ status: 'ready', voices: [], scope: 'account' }))
  await show(<VoiceDiscoveryField profileId="p" modelId="m" value="" update={vi.fn()} disabled={false} />)
  await screen.findByText('settings.voiceDiscovery.failed')
  fireEvent.click(screen.getByText('Refresh'))
  await screen.findByText('settings.voiceDiscovery.empty')
})

it('searches the addressed catalog and renders safe result links without mutating selection', async () => {
  server.service.mockImplementation(async () => stream([{ type: 'result', kind: 'search', text: '', results: [{ title: 'Result', url: 'https://example.org', snippet: 'Found' }, { title: 'Unsafe', url: 'javascript:alert(1)', snippet: '' }] }]))
  await show(<ServicePreviewPanel service="search" profile={profile} />)
  fireEvent.change(screen.getByLabelText('settings.servicePreview.query'), { target: { value: 'a real question' } })
  fireEvent.click(screen.getByRole('button', { name: 'settings.servicePreview.action.search' }))
  await screen.findByRole('link', { name: 'Result' })
  expect(screen.queryByRole('link', { name: 'Unsafe' })).toBeNull()
  const sent = JSON.parse(String(serviceCall(0).body))
  expect(sent.profile_id).toBe('p')
  expect(sent.text).toBe('a real question')
  expect(sent.catalog.services.search.active_profile_id).toBe('old')
})

it('uploads real audio and displays its transcript', async () => {
  server.service.mockImplementation(async () => stream([{ type: 'result', kind: 'transcript', text: 'Hello from the recording' }]))
  await show(<ServicePreviewPanel service="stt" profile={profile} model={profile.models[0]} />)
  fireEvent.change(screen.getByLabelText('settings.servicePreview.audio'), { target: { files: [new File(['spoken audio'], 'speech.wav', { type: 'audio/wav' })] } })
  fireEvent.click(screen.getByRole('button', { name: 'settings.servicePreview.action.stt' }))
  await screen.findByText('Hello from the recording')
  expect(JSON.parse(String(serviceCall(0).body)).audio).toBe(btoa('spoken audio'))
})
