// Modified by the Gradus project, 2026.
import React, { useEffect } from 'react'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import i18next from 'i18next'
import { beforeEach, expect, it, vi } from 'vitest'
import { initI18n } from '@/i18n/init'
import { SettingsProvider, useSettings } from '@/features/settings/store/SettingsStore'
import { UiSettingsProvider } from '@/features/settings/store/UiSettingsProvider'
import Appearance from '@/features/settings/sections/AppearanceSettingsSection'
import { LEARNING_DISPLAY_APPLIED } from '@/lib/learning-display'
import { THEME_STORAGE_KEY } from '@/lib/theme'
import { recoveryPrincipal, updateRecoveryPrincipal } from '@/core/account/recovery-principal'
import {
  AppShellTestProvider,
  jsonResponse,
  stubFetch,
  type FetchHandler,
  type RecordedFetch,
} from '@/tests/helpers/boundary'

initI18n('en')

vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('next/dynamic', () => ({ default: () => () => null }))

let settings: ReturnType<typeof useSettings>
let live: Record<string, unknown>
let failLoad: boolean
let failApply: boolean
let calls: RecordedFetch[] = []
let customHandler: FetchHandler | null = null

function Capture() {
  const value = useSettings()
  useEffect(() => {
    settings = value
  }, [value])
  return null
}

function settingsTree() {
  return (
    <AppShellTestProvider
      value={{
        codeBlockTheme: 'github-dark',
        codeBlockShowLineNumbers: false,
        codeBlockWrapLongLines: false,
      }}
    >
      <SettingsProvider>
        <UiSettingsProvider>
          <Capture />
          <Appearance />
        </UiSettingsProvider>
      </SettingsProvider>
    </AppShellTestProvider>
  )
}

async function mount() {
  render(settingsTree())
  await waitFor(() => expect(settings.settingsLoading).toBe(false))
}

function uiWrites() {
  return calls.filter(c => c.pathname === '/api/settings/ui' && c.method === 'PUT')
}

function defaultFetchHandler(req: RecordedFetch): Response | undefined {
  if (req.pathname === '/api/settings') {
    return jsonResponse({ ui: live }, failLoad ? 503 : 200)
  }
  if (req.pathname === '/api/settings/display') {
    return jsonResponse(live)
  }
  if (req.pathname === '/api/settings/ui' && req.method === 'PUT') {
    if (failApply) return jsonResponse({ detail: 'Write failed' }, 503)
    live = { ...live, ...(req.json() as Record<string, unknown>) }
    return jsonResponse(live)
  }
  return undefined
}

beforeEach(async () => {
  localStorage.clear()
  localStorage.setItem(THEME_STORAGE_KEY, 'snow')
  await i18next.changeLanguage('en')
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
  customHandler = null
  const stub = stubFetch(req => {
    if (customHandler) return customHandler(req)
    return defaultFetchHandler(req)
  })
  calls = stub.calls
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
  const payload = uiWrites()[0].json() as Record<string, unknown>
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

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>(finish => {
    resolve = finish
  })
  return { promise, resolve }
}

function fullReads() {
  return calls.filter(c => c.pathname === '/api/settings').length
}

it.each(['single-user', 'user:alice'])(
  'restarts a cold full settings load when %s resolves',
  async owner => {
    let finishInitial!: (value: Response) => void
    const initialResponse = new Promise<Response>(resolve => {
      finishInitial = resolve
    })
    let fullReadsCount = 0
    const writeOwners: Array<string | null> = []
    live = { ...live, theme: 'snow', content_font_scale: 125, content_line_spacing: 'compact' }
    customHandler = req => {
      if (req.pathname === '/api/settings') {
        fullReadsCount += 1
        if (fullReadsCount === 1) return initialResponse
      }
      if (req.pathname === '/api/settings/ui' && req.method === 'PUT') {
        writeOwners.push(recoveryPrincipal())
      }
      return defaultFetchHandler(req)
    }
    render(settingsTree())
    await waitFor(() => expect(fullReadsCount).toBe(1))
    expect(settings.settingsLoading).toBe(true)
    act(() => {
      if (owner === 'single-user') updateRecoveryPrincipal({ enabled: false, authenticated: true })
      else switchAccount('alice')
    })
    await waitFor(() => expect(fullReadsCount).toBe(2))
    await act(async () => {
      finishInitial(jsonResponse({ ui: { ...live, theme: 'dark', content_font_scale: 90 } }))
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
  const abandoned = deferred<Response>()
  const replacement = deferred<Response>()
  let reads = 0
  customHandler = req => {
    if (req.pathname === '/api/settings') {
      return ++reads === 1 ? abandoned.promise : replacement.promise
    }
    return defaultFetchHandler(req)
  }
  render(<React.StrictMode>{settingsTree()}</React.StrictMode>)
  await waitFor(() => expect(reads).toBe(2))
  expect(settings.settingsLoading).toBe(true)
  await act(async () => {
    replacement.resolve(jsonResponse({ ui: { ...live, theme: 'snow', content_font_scale: 125 } }))
  })
  await waitFor(() => expect(settings.contentFontScale).toBe(125))
  expect(settings.settingsLoading).toBe(false)
  expect(settings.theme).toBe('snow')
  await act(async () => {
    abandoned.resolve(jsonResponse({ ui: { ...live, theme: 'dark', content_font_scale: 90 } }))
  })
  expect(settings.contentFontScale).toBe(125)
  expect(reads).toBe(2)
})

it('replaces resolved Alice initial loading with Bob settings', async () => {
  switchAccount('alice')
  const abandoned = deferred<Response>()
  const replacement = deferred<Response>()
  let reads = 0
  customHandler = req => {
    if (req.pathname === '/api/settings') {
      return ++reads === 1 ? abandoned.promise : replacement.promise
    }
    return defaultFetchHandler(req)
  }
  render(settingsTree())
  await waitFor(() => expect(reads).toBe(1))
  act(() => switchAccount('bob'))
  await waitFor(() => expect(reads).toBe(2))
  await act(async () => {
    replacement.resolve(jsonResponse({ ui: { ...live, theme: 'snow', content_font_scale: 90 } }))
  })
  await waitFor(() => expect(settings.contentFontScale).toBe(90))
  expect(settings.settingsLoading).toBe(false)
  expect(settings.theme).toBe('snow')
  await act(async () => {
    abandoned.resolve(jsonResponse({ ui: { ...live, theme: 'dark', content_font_scale: 150 } }))
  })
  expect(settings.contentFontScale).toBe(90)
})

it('uses the ownership epoch for Alice → Bob → Alice while the initial gate is pending', async () => {
  switchAccount('alice')
  const requests = Array.from({ length: 3 }, () => deferred<Response>())
  let reads = 0
  customHandler = req => {
    if (req.pathname === '/api/settings') return requests[reads++].promise
    return defaultFetchHandler(req)
  }
  render(settingsTree())
  await waitFor(() => expect(reads).toBe(1))
  act(() => switchAccount('bob'))
  await waitFor(() => expect(reads).toBe(2))
  act(() => switchAccount('alice'))
  await waitFor(() => expect(reads).toBe(3))
  await act(async () => {
    requests[2].resolve(jsonResponse({ ui: { ...live, theme: 'snow', content_font_scale: 125 } }))
  })
  await waitFor(() => expect(settings.contentFontScale).toBe(125))
  await act(async () => {
    requests[1].resolve(jsonResponse({ ui: { ...live, theme: 'dark', content_font_scale: 90 } }))
    requests[0].resolve(jsonResponse({ ui: { ...live, theme: 'dark', content_font_scale: 150 } }))
  })
  expect(settings.settingsLoading).toBe(false)
  expect(settings.contentFontScale).toBe(125)
  expect(settings.theme).toBe('snow')
})

it.each(['pending', 'loaded'])(
  'does not reload or invalidate %s settings when the translation callback changes',
  async state => {
    switchAccount('alice')
    const initial = deferred<Response>()
    if (state === 'pending') {
      customHandler = req =>
        req.pathname === '/api/settings' ? initial.promise : defaultFetchHandler(req)
    }
    const view = render(settingsTree())
    await waitFor(() => expect(fullReads()).toBe(1))
    if (state === 'loaded') {
      await waitFor(() => expect(settings.settingsLoading).toBe(false))
      await act(async () => {
        await settings.updateContentFontScale(150)
      })
    }
    await act(async () => {
      await i18next.changeLanguage('zh')
    })
    view.rerender(settingsTree())
    expect(fullReads()).toBe(1)
    if (state === 'pending') {
      await act(async () => {
        initial.resolve(jsonResponse({ ui: { ...live, theme: 'snow', content_font_scale: 125 } }))
      })
      await waitFor(() => expect(settings.contentFontScale).toBe(125))
      expect(settings.theme).toBe('snow')
    } else expect(settings.contentFontScale).toBe(150)
    expect(settings.settingsLoading).toBe(false)
    expect(fullReads()).toBe(1)
  }
)
