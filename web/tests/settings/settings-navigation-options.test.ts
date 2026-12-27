// Modified by the Gradus project, 2026.
// Covers the settings navigator and supported response-language options.
import assert from 'node:assert/strict'
import test from 'node:test'

import * as settingsContext from '../../features/settings/store/SettingsStore'
import {
  isResponseLanguage,
} from '../../context/app-shell-storage'

// ─── 验收 2：常量与纯函数契约（修复卡可直接领取的夹具） ─────────────────────

test('TOUR_STEPS walk the settings navigator in order with complete steps', () => {
  const steps = settingsContext.TOUR_STEPS

  assert.ok(steps.length > 0, 'the tour must have steps')
  for (const step of steps) {
    assert.ok(step.target.length > 0, 'every step names a data-tour target')
    assert.ok(step.route.startsWith('/settings/'), 'tour steps live under /settings')
    assert.ok(step.titleKey.length > 0, 'every step has a title i18n key')
    assert.ok(step.descKey.length > 0, 'every step has a description i18n key')
  }
  const routes = steps.map(step => step.route)
  assert.equal(new Set(routes).size, routes.length, 'no duplicated tour routes')
  // The tour is ordered: status first, then navigator pages.
  assert.deepEqual(routes, [
    '/settings/status',
    '/settings/appearance',
    '/settings/network',
    '/settings/llm',
    '/settings/knowledge',
  ])
})

test('RESPONSE_LANGUAGE_OPTIONS covers the supported response languages exactly once each', () => {
  const options = settingsContext.RESPONSE_LANGUAGE_OPTIONS

  assert.equal(option_label(options, "ja"), "日本語")
  const values = options.map(option => option.value)
  assert.equal(new Set(values).size, values.length, 'no duplicated codes')
  for (const value of values) {
    assert.ok(isResponseLanguage(value), `${value} must be a valid ResponseLanguage`)
    assert.ok(option_label(options, value).length > 0, 'every option has a label')
  }
})

function option_label(
  options: ReadonlyArray<{ value: string; label: string }>,
  value: string
): string {
  return options.find(option => option.value === value)!.label
}
