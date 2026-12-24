// Modified by the Gradus project, 2026.
import React, { useEffect } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { SettingsProvider, useSettings } from '@/features/settings/store/SettingsStore'
import { UiSettingsProvider } from '@/features/settings/store/UiSettingsProvider'
import Appearance from '@/features/settings/sections/AppearanceSettingsSection'
import { LEARNING_DISPLAY_APPLIED } from '@/lib/learning-display'
import { THEME_STORAGE_KEY } from '@/lib/theme'
import { recoveryPrincipal, updateRecoveryPrincipal } from '@/lib/recovery-principal'
const mocks = vi.hoisted(() => ({ fetch: vi.fn(), t: (key: string) => key }))
vi.mock('@/lib/api', () => ({
  apiUrl: (s: string) => s,
  apiFetch: (...args: unknown[]) => mocks.fetch(...args),
}))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: mocks.t }),
}))
vi.mock('next/dynamic', () => ({ default: () => () => null }))
vi.mock('@/context/AppShellContext', () => ({
  useAppShell: () => ({
    codeBlockTheme: 'github',
    codeBlockShowLineNumbers: false,
    codeBlockWrapLongLines: false,
  }),
}))
vi.mock('@/lib/llm-options', () => ({ invalidateLLMOptionsCache: vi.fn() }))
let settings: ReturnType<typeof useSettings>
let live: Record<string, unknown>
let failLoad: boolean
let failApply: boolean
const response = (data: unknown, ok = true) => ({
  ok,
  status: ok ? 200 : 503,
  json: async () => data,
})
function Capture() {
  const value = useSettings()
  useEffect(() => {
    settings = value
  }, [value])
  return null
}
async function mount() {
  render(
    <SettingsProvider>
      <UiSettingsProvider>
        <Capture />
        <Appearance />
      </UiSettingsProvider>
    </SettingsProvider>
  )
  await waitFor(() => expect(settings.settingsLoading).toBe(false))
}
function uiWrites() {
  return mocks.fetch.mock.calls.filter(
    ([url, init]) => url === '/api/settings/ui' && init?.method === 'PUT'
  )
}
beforeEach(() => {
  localStorage.clear()
  localStorage.setItem(THEME_STORAGE_KEY, 'snow')
  mocks.t = (key: string) => key
  updateRecoveryPrincipal(null)
  live = {
    theme: 'system',
    language: 'en',
    response_language: 'en',
    content_font_scale: 110,
    content_line_spacing: 'compact',
  }
  failLoad = false
  failApply = false
  mocks.fetch.mockReset()
  mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? 'GET'
    if (url === '/api/settings') return response({ ui: live }, !failLoad)
    if (url === '/api/settings/display') return response(live)
    if (url === '/api/settings/ui' && method === 'PUT') {
      if (failApply) return response({ detail: 'Write failed' }, false)
      live = { ...live, ...JSON.parse(String(init?.body)) }
      return response(live)
    }
    return response({})
  })
})
it('persists learning text size, line spacing, and reset immediately', async () => {
  const applied = vi.fn()
  window.addEventListener(LEARNING_DISPLAY_APPLIED, applied)
  try {
    await mount()
    applied.mockClear()
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Learning text size'), {
        target: { value: '150' },
      })
    })
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Learning line spacing'), {
        target: { value: 'relaxed' },
      })
    })
    expect(
      screen.getByTestId('learning-text-preview').style.getPropertyValue('--learning-font-scale')
    ).toBe('1.5')
    await waitFor(() => expect(uiWrites()).toHaveLength(2))
    expect(live.content_font_scale).toBe(150)
    expect(live.content_line_spacing).toBe('relaxed')
    expect(applied).toHaveBeenCalled()

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Reset learning text' }))
    })
    await waitFor(() => expect(uiWrites()).toHaveLength(3))
    expect(settings.contentFontScale).toBe(100)
    expect(settings.contentLineSpacing).toBe('normal')
    expect(live.content_font_scale).toBe(100)
    expect(live.content_line_spacing).toBe('normal')
    expect(settings.theme).toBe('snow')
  } finally {
    window.removeEventListener(LEARNING_DISPLAY_APPLIED, applied)
  }
})
it('reverts optimistic learning display state when PUT /api/settings/ui fails', async () => {
  await mount()
  const applied = vi.fn()
  window.addEventListener(LEARNING_DISPLAY_APPLIED, applied)
  try {
    applied.mockClear()
    failApply = true
    await act(async () => {
      fireEvent.change(screen.getByLabelText('Learning text size'), {
        target: { value: '150' },
      })
    })
    await waitFor(() => expect(settings.contentFontScale).toBe(110))
    expect(live.content_font_scale).toBe(110)
    expect(screen.getByRole('alert')).toBeTruthy()
  } finally {
    window.removeEventListener(LEARNING_DISPLAY_APPLIED, applied)
  }
})
it('omits unknown display values after a failed load', async () => {
  failLoad = true
  await mount()
  await act(async () => {
    await settings.updateLanguage('zh')
  })
  const payload = JSON.parse(uiWrites()[0][1].body)
  expect(payload).not.toHaveProperty('content_font_scale')
  expect(payload).not.toHaveProperty('content_line_spacing')
  expect(live.content_font_scale).toBe(110)
})
it('inherits omitted server spacing when explicitly updating size after a failed load', async () => {
  failLoad = true
  await mount()
  await act(async () => {
    await settings.updateContentFontScale(150)
  })
  expect(settings.contentFontScale).toBe(150)
  expect(settings.contentLineSpacing).toBe('compact')
  expect(live.content_line_spacing).toBe('compact')
})

const switchAccount = (id: string) =>
  updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: id })

function settingsTree() {
  return (
    <SettingsProvider>
      <UiSettingsProvider>
        <Capture />
        <Appearance />
      </UiSettingsProvider>
    </SettingsProvider>
  )
}
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(finish => {
    resolve = finish
  })
  return { promise, resolve }
}
function fullReads() {
  return mocks.fetch.mock.calls.filter(([url]) => url === '/api/settings').length
}

it.each(['single-user', 'user:alice'])(
  'restarts a cold full settings load when %s resolves',
  async owner => {
    let finishInitial!: (value: unknown) => void
    const initialResponse = new Promise(resolve => {
      finishInitial = resolve
    })
    let fullReadsCount = 0
    const writeOwners: Array<string | null> = []
    const fallback = mocks.fetch.getMockImplementation()!
    live = { ...live, theme: 'snow', content_font_scale: 125, content_line_spacing: 'compact' }
    mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) => {
      if (url === '/api/settings') {
        fullReadsCount += 1
        if (fullReadsCount === 1) return initialResponse
      }
      if (url === '/api/settings/ui' && init?.method === 'PUT')
        writeOwners.push(recoveryPrincipal())
      return fallback(url, init)
    })
    render(settingsTree())
    await waitFor(() => expect(fullReadsCount).toBe(1))
    expect(settings.settingsLoading).toBe(true)
    act(() => {
      if (owner === 'single-user') updateRecoveryPrincipal({ enabled: false, authenticated: true })
      else switchAccount('alice')
    })
    await waitFor(() => expect(fullReadsCount).toBe(2))
    await act(async () => {
      finishInitial(response({ ui: { ...live, theme: 'dark', content_font_scale: 90 } }))
    })
    await waitFor(() => expect(settings.settingsLoading).toBe(false))
    expect(settings.contentFontScale).toBe(125)
    expect(settings.theme).toBe('snow')
    expect(settings.contentLineSpacing).toBe('compact')
    expect(settings.settingsError).toBeNull()
    await act(async () => {
      await settings.updateContentFontScale(150)
    })
    expect(writeOwners).toEqual([owner])
    expect(live.content_font_scale).toBe(150)
  }
)

it('restarts the unsettled initial read during actual StrictMode effect replay', async () => {
  switchAccount('alice')
  const abandoned = deferred<ReturnType<typeof response>>()
  const replacement = deferred<ReturnType<typeof response>>()
  const fallback = mocks.fetch.getMockImplementation()!
  let reads = 0
  mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === '/api/settings') return ++reads === 1 ? abandoned.promise : replacement.promise
    return fallback(url, init)
  })
  render(<React.StrictMode>{settingsTree()}</React.StrictMode>)
  await waitFor(() => expect(reads).toBe(2))
  expect(settings.settingsLoading).toBe(true)
  await act(async () => {
    replacement.resolve(response({ ui: { ...live, theme: 'snow', content_font_scale: 125 } }))
  })
  await waitFor(() => expect(settings.contentFontScale).toBe(125))
  expect(settings.settingsLoading).toBe(false)
  expect(settings.theme).toBe('snow')
  await act(async () => {
    abandoned.resolve(response({ ui: { ...live, theme: 'dark', content_font_scale: 90 } }))
  })
  expect(settings.contentFontScale).toBe(125)
  expect(reads).toBe(2)
})

it('replaces resolved Alice initial loading with Bob settings', async () => {
  switchAccount('alice')
  const abandoned = deferred<ReturnType<typeof response>>()
  const replacement = deferred<ReturnType<typeof response>>()
  const fallback = mocks.fetch.getMockImplementation()!
  let reads = 0
  mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === '/api/settings') return ++reads === 1 ? abandoned.promise : replacement.promise
    return fallback(url, init)
  })
  render(settingsTree())
  await waitFor(() => expect(reads).toBe(1))
  act(() => switchAccount('bob'))
  await waitFor(() => expect(reads).toBe(2))
  await act(async () => {
    replacement.resolve(response({ ui: { ...live, theme: 'snow', content_font_scale: 90 } }))
  })
  await waitFor(() => expect(settings.contentFontScale).toBe(90))
  expect(settings.settingsLoading).toBe(false)
  expect(settings.theme).toBe('snow')
  await act(async () => {
    abandoned.resolve(response({ ui: { ...live, theme: 'dark', content_font_scale: 150 } }))
  })
  expect(settings.contentFontScale).toBe(90)
})

it('uses the ownership epoch for Alice → Bob → Alice while the initial gate is pending', async () => {
  switchAccount('alice')
  const requests = Array.from({ length: 3 }, () => deferred<ReturnType<typeof response>>())
  const fallback = mocks.fetch.getMockImplementation()!
  let reads = 0
  mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === '/api/settings') return requests[reads++].promise
    return fallback(url, init)
  })
  render(settingsTree())
  await waitFor(() => expect(reads).toBe(1))
  act(() => switchAccount('bob'))
  await waitFor(() => expect(reads).toBe(2))
  act(() => switchAccount('alice'))
  await waitFor(() => expect(reads).toBe(3))
  await act(async () => {
    requests[2].resolve(response({ ui: { ...live, theme: 'snow', content_font_scale: 125 } }))
  })
  await waitFor(() => expect(settings.contentFontScale).toBe(125))
  await act(async () => {
    requests[1].resolve(response({ ui: { ...live, theme: 'dark', content_font_scale: 90 } }))
    requests[0].resolve(response({ ui: { ...live, theme: 'dark', content_font_scale: 150 } }))
  })
  expect(settings.settingsLoading).toBe(false)
  expect(settings.contentFontScale).toBe(125)
  expect(settings.theme).toBe('snow')
})

it.each(['pending', 'loaded'])(
  'does not reload or invalidate %s settings when the translation callback changes',
  async state => {
    switchAccount('alice')
    const initial = deferred<ReturnType<typeof response>>()
    const fallback = mocks.fetch.getMockImplementation()!
    if (state === 'pending') {
      mocks.fetch.mockImplementation(async (url: string, init?: RequestInit) =>
        url === '/api/settings' ? initial.promise : fallback(url, init)
      )
    }
    const view = render(settingsTree())
    await waitFor(() => expect(fullReads()).toBe(1))
    if (state === 'loaded') {
      await waitFor(() => expect(settings.settingsLoading).toBe(false))
      await act(async () => {
        await settings.updateContentFontScale(150)
      })
    }
    mocks.t = (key: string) => key
    view.rerender(settingsTree())
    expect(fullReads()).toBe(1)
    if (state === 'pending') {
      await act(async () => {
        initial.resolve(response({ ui: { ...live, theme: 'snow', content_font_scale: 125 } }))
      })
      await waitFor(() => expect(settings.contentFontScale).toBe(125))
      expect(settings.theme).toBe('snow')
    } else expect(settings.contentFontScale).toBe(150)
    expect(settings.settingsLoading).toBe(false)
    expect(fullReads()).toBe(1)
  }
)
