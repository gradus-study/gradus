// Modified by the Gradus project, 2026.
// Covers backend synchronization and persistence of code-block settings.
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  getDispatchedEvents,
  getMockLocalStorage,
  recordingFetcher,
  resetStorage,
  setMockLocalStorage,
} from '../helpers/settings-store-support'
import * as settingsContext from '../../features/settings/store/SettingsStore'
import {
  CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
  CODE_BLOCK_SETTINGS_EVENT,
  CODE_BLOCK_THEME_STORAGE_KEY,
  CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
  readStoredCodeBlockShowLineNumbers,
  readStoredCodeBlockTheme,
  readStoredCodeBlockWrapLongLines,
} from '../../context/app-shell-storage'
import type { UiSettings } from '../../features/settings/store/SettingsStore'

// ─── patch 后本地存储与 store 同步 ─────────────────────────────────

test('sync writes backend-loaded code-block values into app-shell storage and returns the normalized values', () => {
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_theme: 'dracula',
    code_block_show_line_numbers: true,
    code_block_wrap_long_lines: true,
  })

  assert.deepEqual(normalized, {
    code_block_theme: 'dracula',
    code_block_show_line_numbers: true,
    code_block_wrap_long_lines: true,
  })
  // The app-shell storage mirrors exactly what the backend sent.
  assert.equal(readStoredCodeBlockTheme(), 'dracula')
  assert.equal(readStoredCodeBlockShowLineNumbers(), true)
  assert.equal(readStoredCodeBlockWrapLongLines(), true)
  const mockLocalStorage = getMockLocalStorage()
  assert.equal(
    mockLocalStorage[CODE_BLOCK_THEME_STORAGE_KEY],
    'dracula',
    'raw theme key should hold the theme id'
  )
  assert.equal(
    mockLocalStorage[CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY],
    'true',
    'raw switch keys are stored as strings'
  )
  assert.equal(mockLocalStorage[CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY], 'true')
})

test('sync announces every code-block value through the app-shell settings event', () => {
  resetStorage()

  settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_theme: 'github',
    code_block_show_line_numbers: false,
    code_block_wrap_long_lines: true,
  })

  const dispatchedEvents = getDispatchedEvents()
  const events = dispatchedEvents.filter(event => event.type === CODE_BLOCK_SETTINGS_EVENT)
  assert.equal(events.length, 3, 'one event per written code-block setting')
  assert.deepEqual(
    events.map(event => event.detail),
    [
      { codeBlockTheme: 'github' },
      { codeBlockShowLineNumbers: false },
      { codeBlockWrapLongLines: true },
    ]
  )
})

test('sync makes backend values win over stale local ones', () => {
  resetStorage()
  let mockLocalStorage = getMockLocalStorage()
  mockLocalStorage = {
    [CODE_BLOCK_THEME_STORAGE_KEY]: 'oneDark',
    [CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY]: 'false',
    [CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY]: 'false',
  }
  setMockLocalStorage(mockLocalStorage)

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_theme: 'dracula',
    code_block_show_line_numbers: true,
    code_block_wrap_long_lines: true,
  })

  assert.deepEqual(normalized, {
    code_block_theme: 'dracula',
    code_block_show_line_numbers: true,
    code_block_wrap_long_lines: true,
  })
  assert.equal(readStoredCodeBlockTheme(), 'dracula')
  assert.equal(readStoredCodeBlockShowLineNumbers(), true)
  assert.equal(readStoredCodeBlockWrapLongLines(), true)
})

test('persistUiSettingsPatch PUTs the patch to the workspace-scoped ui endpoint', async () => {
  const { calls, fetcher } = recordingFetcher()

  await settingsContext.persistUiSettingsPatch({ code_block_theme: 'dracula' }, fetcher)

  assert.equal(calls.length, 1)
  const { input, init } = calls[0]
  assert.match(String(input), /\/api\/settings\/ui\?dt_workspace=$/)
  assert.equal(init?.method, 'PUT')
  assert.equal((init?.headers as Record<string, string>)['Content-Type'], 'application/json')
  assert.deepEqual(JSON.parse(String(init?.body)), {
    code_block_theme: 'dracula',
  })
})

test('persistUiSettingsPatch never sends the browser-local theme', async () => {
  const { calls, fetcher } = recordingFetcher()
  const patch: Partial<UiSettings> = {
    theme: 'glass',
    language: 'zh',
    response_language: 'zh',
    code_block_theme: 'oneDark',
    code_block_show_line_numbers: false,
    code_block_wrap_long_lines: true,
  }

  await settingsContext.persistUiSettingsPatch(patch, fetcher)

  assert.deepEqual(JSON.parse(String(calls[0].init?.body)), {
    language: 'zh',
    response_language: 'zh',
    code_block_theme: 'oneDark',
    code_block_show_line_numbers: false,
    code_block_wrap_long_lines: true,
  })
})

test('persistUiSettingsPatch surfaces fetch failures instead of swallowing them', async () => {
  await assert.rejects(
    settingsContext.persistUiSettingsPatch({ theme: 'dark' }, async () => {
      throw new Error('network down')
    }),
    /network down/
  )
})
