// Modified by the Gradus project, 2026.
// Covers normalization and server-side safety for code-block settings.
import assert from 'node:assert/strict'
import test from 'node:test'

import {
  getMockLocalStorage,
  resetStorage,
} from '../helpers/settings-store-support'
import * as settingsContext from '../../features/settings/store/SettingsStore'
import {
  CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY,
  CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY,
  DEFAULT_CODE_BLOCK_THEME,
  readStoredCodeBlockShowLineNumbers,
  readStoredCodeBlockTheme,
  readStoredCodeBlockWrapLongLines,
} from '../../context/app-shell-storage'
import type { UiSettings } from '../../features/settings/store/SettingsStore'

// ─── 非法值归一化不抛错 ────────────────────────────────────────────

test('sync on an empty patch falls back to defaults without throwing', () => {
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({})

  assert.deepEqual(normalized, {
    code_block_theme: DEFAULT_CODE_BLOCK_THEME,
    code_block_show_line_numbers: false,
    code_block_wrap_long_lines: false,
  })
  assert.equal(readStoredCodeBlockTheme(), DEFAULT_CODE_BLOCK_THEME)
})

test('sync normalizes null, empty and whitespace-only themes to the default', () => {
  for (const theme of [null, undefined, '', '   '] as Array<string | null | undefined>) {
    resetStorage()
    const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
      code_block_theme: theme as UiSettings['code_block_theme'],
    })
    assert.equal(
      normalized.code_block_theme,
      DEFAULT_CODE_BLOCK_THEME,
      `theme ${JSON.stringify(theme)} should normalize to the default`
    )
    assert.equal(readStoredCodeBlockTheme(), DEFAULT_CODE_BLOCK_THEME)
  }
})

test('sync trims surrounding whitespace from a valid theme id', () => {
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_theme: '  dracula  ',
  })

  assert.equal(normalized.code_block_theme, 'dracula')
  assert.equal(readStoredCodeBlockTheme(), 'dracula')
})

test("sync accepts case-insensitive string 'true' for both switches", () => {
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_show_line_numbers: 'True',
    code_block_wrap_long_lines: 'TRUE',
  } as unknown as Partial<UiSettings>)

  assert.equal(normalized.code_block_show_line_numbers, true)
  assert.equal(normalized.code_block_wrap_long_lines, true)
  assert.equal(readStoredCodeBlockShowLineNumbers(), true)
  assert.equal(readStoredCodeBlockWrapLongLines(), true)
})

test('sync keeps an explicit boolean false — it must never be coerced to true', () => {
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_show_line_numbers: false,
    code_block_wrap_long_lines: false,
  })

  assert.equal(normalized.code_block_show_line_numbers, false)
  assert.equal(normalized.code_block_wrap_long_lines, false)
  assert.equal(readStoredCodeBlockShowLineNumbers(), false)
  assert.equal(readStoredCodeBlockWrapLongLines(), false)
})

test('sync maps missing and non-truthy garbage switch values to false without throwing', () => {
  const garbage: Array<unknown> = [
    undefined,
    null,
    0,
    1,
    'false',
    'False',
    'yes',
    'on',
    '1',
    {},
    [],
  ]
  for (const value of garbage) {
    resetStorage()
    const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
      code_block_show_line_numbers: value as UiSettings['code_block_show_line_numbers'],
      code_block_wrap_long_lines: value as UiSettings['code_block_wrap_long_lines'],
    })
    assert.equal(
      normalized.code_block_show_line_numbers,
      false,
      `line-numbers value ${JSON.stringify(value)} should normalize to false`
    )
    assert.equal(
      normalized.code_block_wrap_long_lines,
      false,
      `wrap-lines value ${JSON.stringify(value)} should normalize to false`
    )
    assert.equal(readStoredCodeBlockShowLineNumbers(), false)
    assert.equal(readStoredCodeBlockWrapLongLines(), false)
  }
})

test("sync stringifies any value whose String() form is 'true' to boolean true", () => {
  // Documented contract: the check is `=== true || String(v).toLowerCase() === "true"`,
  // so anything coercing to the string "true" (case-insensitive) counts as on.
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_show_line_numbers: ['true'],
    code_block_wrap_long_lines: { toString: () => 'TRUE' },
  } as unknown as Partial<UiSettings>)

  assert.equal(normalized.code_block_show_line_numbers, true)
  assert.equal(normalized.code_block_wrap_long_lines, true)
  assert.equal(readStoredCodeBlockShowLineNumbers(), true)
  assert.equal(readStoredCodeBlockWrapLongLines(), true)
})

test('sync with a fully garbage patch still persists an internally consistent state', () => {
  resetStorage()

  const normalized = settingsContext.syncLoadedCodeBlockSettingsToAppShell({
    code_block_theme: null,
    code_block_show_line_numbers: {
      unexpected: 'field',
    } as unknown as UiSettings['code_block_show_line_numbers'],
    code_block_wrap_long_lines: 42 as unknown as UiSettings['code_block_wrap_long_lines'],
  } as unknown as Partial<UiSettings>)

  // Whatever was normalized is exactly what was persisted — storage can
  // never disagree with the store after a sync, even for garbage input.
  assert.equal(normalized.code_block_theme, DEFAULT_CODE_BLOCK_THEME)
  assert.equal(normalized.code_block_show_line_numbers, false)
  assert.equal(normalized.code_block_wrap_long_lines, false)
  const mockLocalStorage = getMockLocalStorage()
  assert.equal(
    mockLocalStorage[CODE_BLOCK_SHOW_LINE_NUMBERS_STORAGE_KEY],
    String(normalized.code_block_show_line_numbers)
  )
  assert.equal(
    mockLocalStorage[CODE_BLOCK_WRAP_LONG_LINES_STORAGE_KEY],
    String(normalized.code_block_wrap_long_lines)
  )
  assert.equal(readStoredCodeBlockShowLineNumbers(), normalized.code_block_show_line_numbers)
  assert.equal(readStoredCodeBlockWrapLongLines(), normalized.code_block_wrap_long_lines)
})

test('sync without a window object is a no-op, not a crash (SSR guard)', () => {
  const originalWindow = global.window
  // @ts-expect-error -- simulating server-side rendering
  global.window = undefined
  try {
    assert.doesNotThrow(() =>
      settingsContext.syncLoadedCodeBlockSettingsToAppShell({
        code_block_theme: 'dracula',
        code_block_show_line_numbers: true,
      })
    )
  } finally {
    global.window = originalWindow
  }
})
