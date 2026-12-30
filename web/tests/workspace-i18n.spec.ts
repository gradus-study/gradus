// Modified by the Gradus project, 2026.

import { expect, it } from 'vitest'
import { ensureLanguage, initI18n } from '@/i18n/init'

it('loads current workspace translations in the runtime namespace', async () => {
  const i18n = initI18n()
  await ensureLanguage('zh')
  const t = i18n.getFixedT('zh', 'app')
  expect(t('MCP services')).toBe('MCP 服务')
  expect(t('Workspace instructions')).toBe('工作区提示词')
  expect(t('Clear instructions')).toBe('清空提示词')
  expect(t('contextBudget.segment.workspace_instructions')).toBe('工作区提示词')
})
