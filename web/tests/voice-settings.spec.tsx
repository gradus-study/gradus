// Modified by the Gradus project, 2026.
import React, { useEffect } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { initI18n } from '@/i18n/init'
import { VoicePreviewPanel } from '@/components/settings/VoicePreviewPanel'
import { VoiceModelFields } from '@/components/settings/VoiceModelFields'
import { ModelsWorkspace } from '@/components/settings/ModelsWorkspace'
import { PlayAudioButton } from '@/features/chat/messages/ChatMessageList'
import {
  SettingsProvider,
  useSettings,
  type SettingsContextValue,
} from '@/features/settings/store/SettingsStore'
import { subscribeNotifications, type Notification } from '@/lib/notifications'
import { voiceModelOptions } from '@/lib/voice-settings'
import type { Catalog, VoiceOptions } from '@/lib/model-catalog-types'
import { AppShellTestProvider, jsonResponse, stubFetch } from '@/tests/helpers/boundary'

initI18n('en')

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}))

const options: VoiceOptions = {
  models: [
    {
      id: 'seed-tts-2.0',
      label: '2.0',
      voices: [{ id: 'vivi-v2', label: 'Vivi 2.0', languages: ['zh-cn', 'en'] }],
      languages: [
        { id: 'zh-cn', label: 'Chinese' },
        { id: 'en', label: 'English' },
      ],
      formats: ['mp3', 'wav'],
      speed: { min: 0.5, max: 2, step: 0.05 },
      instructions: true,
    },
    {
      id: 'seed-tts-1.0',
      label: '1.0',
      voices: [{ id: 'sisi-v1', label: 'Sisi 1.0' }],
      languages: [],
      formats: ['mp3', 'wav'],
    },
  ],
  fallback: { id: '', label: '', voices: [], languages: [], formats: ['mp3', 'wav'] },
  docs_url: 'https://example.test/docs',
}

function fixture(): Catalog {
  const services = Object.fromEntries(
    ['llm', 'task', 'embedding', 'search', 'tts', 'stt'].map(key => [
      key,
      { profiles: [], active_profile_id: null, active_model_id: null },
    ])
  ) as unknown as Catalog['services']
  services.tts = {
    active_profile_id: 'p',
    active_model_id: 'old',
    profiles: [
      {
        id: 'p',
        name: 'Speech',
        binding: 'volcengine_speech',
        api_key: '***',
        base_url: '',
        api_version: '',
        models: [
          { id: 'old', name: 'Old', model: 'seed-tts-1.0', voice: 'sisi-v1' },
          {
            id: 'new',
            name: 'Draft voice',
            model: 'seed-tts-2.0',
            voice: 'vivi-v2',
            instructions: 'gently',
          },
        ],
      },
    ],
  }
  return { version: 1, services, connections: [] }
}

let serverCatalog: Catalog
let capturedSettings: SettingsContextValue | null = null
let previewHandler:
  ((request: { json(): unknown; signal?: AbortSignal }) => Response | Promise<Response>) | null =
  null
let ttsHandler: (() => Response | Promise<Response>) | null = null
let fetchControl: ReturnType<typeof stubFetch>
let notifications: Notification[] = []
let unsubscribeNotifications: (() => void) | null = null

function CaptureSettings() {
  const settings = useSettings()
  useEffect(() => {
    capturedSettings = settings
  }, [settings])
  return null
}

function PreviewHarnessInner() {
  const { catalog, saveRegistryWithStatus } = useSettings()
  return (
    <>
      <button
        onClick={() => {
          const current = catalog.services.tts.profiles[0].models[1]
          void saveRegistryWithStatus({
            kind: 'model',
            service: 'tts',
            profile_id: 'p',
            model: { ...current, voice: 'custom-speaker' },
          })
        }}
      >
        Change voice
      </button>
      <VoicePreviewPanel profileId="p" modelId="new" />
    </>
  )
}

function Harness({ workspace = false }: { workspace?: boolean }) {
  return (
    <AppShellTestProvider>
      <SettingsProvider>
        <CaptureSettings />
        {workspace ? <ModelsWorkspace page="voice" /> : <PreviewHarnessInner />}
      </SettingsProvider>
    </AppShellTestProvider>
  )
}

async function renderHarness(opts: { workspace?: boolean; timeout?: string } = {}) {
  if (opts.timeout) {
    serverCatalog.services.tts.profiles[0].models[1].request_timeout = opts.timeout
  }
  render(<Harness workspace={opts.workspace} />)
  await waitFor(() => expect(capturedSettings?.catalogEditable).toBe(true))
}

beforeEach(() => {
  serverCatalog = fixture()
  capturedSettings = null
  previewHandler = null
  ttsHandler = null
  notifications = []
  unsubscribeNotifications = subscribeNotifications(n => {
    notifications.push(n)
  })
  fetchControl = stubFetch(request => {
    if (request.pathname === '/api/settings' && request.method === 'GET') {
      return jsonResponse({
        catalog: serverCatalog,
        providers: {
          llm: [],
          task: [],
          embedding: [],
          search: [],
          tts: [{ value: 'volcengine_speech', voice_options: options }],
          stt: [],
        },
        connection_targets: [],
        ui: {
          theme: 'snow',
          language: 'en',
          response_language: 'en',
          voice_autoplay: false,
        },
      })
    }
    if (request.pathname === '/api/settings/apply/registry' && request.method === 'POST') {
      const edit = request.json() as {
        kind?: string
        service?: string
        profile_id?: string
        model?: Catalog['services']['tts']['profiles'][number]['models'][number]
      }
      const next = structuredClone(serverCatalog)
      if (edit.kind === 'model' && edit.service === 'tts' && edit.model) {
        const profile = next.services.tts.profiles.find(p => p.id === edit.profile_id)
        if (profile) {
          const index = profile.models.findIndex(m => m.id === edit.model!.id)
          if (index >= 0) profile.models[index] = edit.model
        }
      }
      serverCatalog = next
      return jsonResponse({ catalog: serverCatalog })
    }
    if (request.pathname === '/api/settings/voice/voices') {
      return jsonResponse({ status: 'unsupported', scope: 'none', voices: [] })
    }
    if (request.pathname === '/api/settings/voice/preview' && previewHandler) {
      const rawInit =
        fetchControl.fetchSpy.mock.calls[fetchControl.fetchSpy.mock.calls.length - 1]?.[1]
      return previewHandler({ json: () => request.json(), signal: rawInit?.signal ?? undefined })
    }
    if (request.pathname === '/api/voice/tts' && ttsHandler) {
      return ttsHandler()
    }
    return undefined
  })
  URL.createObjectURL = vi.fn(() => 'blob:preview')
  URL.revokeObjectURL = vi.fn()
  window.history.replaceState({}, '', '/settings/voice?profile=p')
})

afterEach(() => {
  unsubscribeNotifications?.()
  unsubscribeNotifications = null
  vi.unstubAllGlobals()
})

it('selects model families without inventing voices for unknown models', () => {
  expect(voiceModelOptions(options, 'seed-tts-2.0')?.voices[0].id).toBe('vivi-v2')
  expect(voiceModelOptions(options, 'private-model')?.voices).toEqual([])
})

it('shows speech parameters without exposing bundled voice choices', async () => {
  const commitField = vi.fn().mockResolvedValue(undefined)
  render(
    <VoiceModelFields
      service="tts"
      provider="volcengine_speech"
      model={fixture().services.tts.profiles[0].models[1]}
      options={options}
      preset={options.models[0]}
      commitField={commitField}
      disabled={false}
    />
  )
  expect(screen.queryByRole('option', { name: 'Vivi 2.0' })).toBeNull()
  expect(screen.queryByRole('option', { name: 'Sisi 1.0' })).toBeNull()
  expect(screen.getByRole('spinbutton', { name: 'Speech speed' }).getAttribute('max')).toBe('2')
  const timeoutInput = screen.getByRole('spinbutton', { name: 'Request timeout (seconds)' })
  fireEvent.change(timeoutInput, {
    target: { value: '180' },
  })
  fireEvent.blur(timeoutInput)
  expect(commitField).not.toHaveBeenCalled()
  fireEvent.keyDown(timeoutInput, { key: 'Enter' })
  await waitFor(() => expect(commitField).toHaveBeenCalledWith('request_timeout', '180'))
})

it('shows the Qwen-Audio voice, regional guidance and documentation for the selected model', () => {
  const preset = {
    id: 'qwen-audio-3.0-tts-plus',
    label: 'Qwen Audio Plus',
    voices: [{ id: 'longanlingxin', label: '龙安灵心 · longanlingxin', languages: ['zh', 'en'] }],
    languages: [
      { id: 'zh', label: 'Chinese' },
      { id: 'en', label: 'English' },
    ],
    formats: ['mp3', 'wav', 'opus', 'pcm'],
    configuration_note: 'Qwen-Audio TTS requires a Beijing API key.',
    docs_url: 'https://help.aliyun.com/zh/model-studio/qwen-audio-tts-voice-list',
  }
  render(
    <VoiceModelFields
      service="tts"
      provider="dashscope"
      model={{ id: 'plus', name: 'Plus', model: preset.id, voice: 'longanlingxin' }}
      options={{ ...options, models: [preset] }}
      preset={preset}
      commitField={vi.fn().mockResolvedValue(undefined)}
      disabled={false}
    />
  )
  expect(screen.queryByRole('combobox', { name: 'Suggested voice' })).toBeNull()
  expect(screen.getByText(preset.configuration_note)).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Provider voice documentation' })).toHaveAttribute(
    'href',
    preset.docs_url
  )
  expect(screen.getByText(/Fetching the model list does not test speech synthesis/)).toBeTruthy()
})

it('switching model preserves an explicit voice without substituting a static voice', async () => {
  await renderHarness({ workspace: true })
  fireEvent.click(screen.getByRole('button', { name: /Draft voice/ }))
  fireEvent.change(screen.getByRole('combobox', { name: 'Model / resource ID' }), {
    target: { value: 'seed-tts-1.0' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Apply' }))
  await waitFor(() =>
    expect(capturedSettings!.catalog.services.tts.profiles[0].models[1].voice).toBe('vivi-v2')
  )
  expect(
    await screen.findByText(
      'This provider/model has no supported live voice lookup with this connection. You can enter a voice ID from your provider; no built-in voice list is used.'
    )
  ).toBeTruthy()
  expect(screen.queryByRole('textbox', { name: 'Voice instructions' })).toBeNull()
  expect(capturedSettings!.catalog.services.tts.active_model_id).toBe('old')
})

it('previews the unsaved model, exposes playback and discards the clip after edits', async () => {
  previewHandler = () =>
    new Response(new Uint8Array([0x52, 0x49, 0x46, 0x46]), {
      status: 200,
      headers: { 'Content-Type': 'audio/wav' },
    })
  await renderHarness()
  fireEvent.change(screen.getByRole('textbox', { name: 'Preview text' }), {
    target: { value: 'Hello there' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Preview voice' }))
  expect(await screen.findByLabelText('Generated voice preview')).toBeTruthy()
  const previewCall = fetchControl.calls.find(c => c.pathname === '/api/settings/voice/preview')!
  const body = previewCall.json() as {
    model_id: string
    text: string
    catalog: Catalog
  }
  expect(body.model_id).toBe('new')
  expect(body.text).toBe('Hello there')
  expect(body.catalog.services.tts.active_model_id).toBe('old')
  fireEvent.click(screen.getByText('Change voice'))
  // React removes the clip from the page first and releases it in the effects that run after; the
  // check of the page can come in between.
  await waitFor(() => {
    expect(screen.queryByLabelText('Generated voice preview')).toBeNull()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:preview')
  })
})

it('aborts stale previews and does not display late audio after voice changes', async () => {
  let finish!: (value: Response) => void
  let previewSignal!: AbortSignal
  previewHandler = ({ signal }) => {
    previewSignal = signal!
    return new Promise<Response>(resolve => {
      finish = resolve
    })
  }
  await renderHarness()
  fireEvent.click(screen.getByRole('button', { name: 'Preview voice' }))
  await waitFor(() => expect(previewSignal).toBeDefined())
  fireEvent.click(screen.getByText('Change voice'))
  await waitFor(() => expect(previewSignal.aborted).toBe(true))
  finish(
    new Response(new Uint8Array([0x52, 0x49, 0x46, 0x46]), {
      status: 200,
      headers: { 'Content-Type': 'audio/wav' },
    })
  )
  await waitFor(() => expect(screen.queryByLabelText('Generated voice preview')).toBeNull())
  expect(URL.createObjectURL).not.toHaveBeenCalled()
})

it('reports failures and allows retry without applying settings', async () => {
  previewHandler = () => jsonResponse({ detail: 'Check the Speech key' }, 400)
  await renderHarness()
  fireEvent.click(screen.getByRole('button', { name: 'Preview voice' }))
  await waitFor(() => expect(screen.getByRole('alert').textContent).toBe('Check the Speech key'))
  expect(screen.getByRole('button', { name: 'Preview voice' }).hasAttribute('disabled')).toBe(false)
})

it('shows the HTTP status for a non-JSON error body instead of a JSON parse error', async () => {
  previewHandler = () =>
    new Response('<!DOCTYPE html><html>Bad Gateway</html>', {
      status: 502,
      headers: { 'Content-Type': 'text/html' },
    })
  await renderHarness()
  fireEvent.click(screen.getByRole('button', { name: 'Preview voice' }))
  await waitFor(() =>
    expect(screen.getByRole('alert').textContent).toBe('Voice preview failed (HTTP 502).')
  )
  expect(screen.queryByText(/Unexpected token/)).toBeNull()
  expect(screen.getByRole('button', { name: 'Preview voice' }).hasAttribute('disabled')).toBe(false)
})

it('lets a slow preview use the configured timeout and cancels at that deadline', async () => {
  await renderHarness({ timeout: '180' })
  let previewSignal!: AbortSignal
  previewHandler = ({ signal }) => {
    previewSignal = signal!
    return new Promise<Response>((_resolve, reject) => {
      signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')))
    })
  }
  vi.useFakeTimers()
  try {
    fireEvent.click(screen.getByRole('button', { name: 'Preview voice' }))
    expect(previewSignal).toBeDefined()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(65000)
    })
    expect(previewSignal.aborted).toBe(false)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120000)
    })
    expect(previewSignal.aborted).toBe(true)
    expect(screen.getByRole('alert').textContent).toContain('Request timeout (seconds)')
  } finally {
    vi.useRealTimers()
  }
})

it('shows a playback timeout instead of silently returning to idle', async () => {
  class FakeAudio {
    play = vi.fn(() => Promise.resolve())
    pause = vi.fn()
    load = vi.fn()
  }
  vi.stubGlobal('Audio', FakeAudio)
  ttsHandler = () => new Response('', { status: 504 })
  render(<PlayAudioButton content="Hello" autoPlayFresh={false} />)
  fireEvent.click(screen.getByRole('button', { name: 'Play aloud' }))
  await waitFor(() =>
    expect(notifications).toContainEqual(
      expect.objectContaining({
        message: expect.stringContaining('Request timeout (seconds)'),
        tone: 'error',
      })
    )
  )
  expect(screen.queryByText('Auto-play replies in this conversation?')).toBeNull()
  expect(screen.getByRole('button', { name: 'Play aloud' }).hasAttribute('disabled')).toBe(false)
})
