// Modified by the Gradus project, 2026.
import { readFileSync, existsSync } from 'node:fs'
import path from 'node:path'
import { describe, it, expect } from 'vitest'
import {
  PROVIDER_ICONS,
  providerIconSpec,
  formatProviderLabel,
  formatConfiguredProviderName,
} from '../lib/provider-branding'

const root = path.resolve(process.cwd(), '..')
const asset = (file: string) => path.join(root, 'web/public/provider-icons', file)

describe('provider branding', () => {
  it('covers every branded provider in all service registries', () => {
    const llm = readFileSync(path.join(root, 'deeptutor/services/provider_registry.py'), 'utf8')
    const services = readFileSync(path.join(root, 'deeptutor/services/config/provider_runtime.py'), 'utf8')
    // Chat models connect only through a custom OpenAI-compatible connection.
    const llmIds = Array.from(llm.matchAll(/ProviderSpec\(\s*"([a-z_]+)"/g), m => m[1])
    expect(llmIds).toEqual(['custom'])
    const ids = new Set([
      ...llmIds,
      ...Array.from(services.matchAll(/^    "([a-z_]+)": \w+ProviderSpec\(/gm), m => m[1]),
    ])
    // Y-API and google-browser-scraper have no verified official brand asset;
    // retain the generic fallback.
    const generic = new Set([
      'none', 'custom', 'y_api',
      'google_browser_scraper', 'xai', // No bundled verified xAI brand asset yet.
      'auto', // The default search chain, not one brand.
    ])
    for (const id of ids) {
      if (generic.has(id)) expect(providerIconSpec(id), id).toBeUndefined()
      else expect(providerIconSpec(id), id).toBeDefined()
    }
  })

  it('ships every referenced asset without external SVG content', () => {
    for (const { file } of Object.values(PROVIDER_ICONS)) {
      expect(existsSync(asset(file)), file).toBe(true)
      const content = readFileSync(asset(file))
      expect(content.length, file).toBeGreaterThan(100)
      if (file.endsWith('.svg')) {
        const svg = content.toString()
        expect(svg).toContain('<svg')
        expect(svg).not.toMatch(/<script|<foreignObject|\bon\w+=|(?:href|src)=["']https?:/i)
      }
    }
  })

  it('normalizes brand keys but leaves unknown custom brands generic', () => {
    expect(providerIconSpec(' OpenAI ')).toEqual(providerIconSpec('openai'))
    for (const id of ['my-gateway', '__proto__', 'constructor', '', null]) {
      expect(providerIconSpec(id)).toBeUndefined()
    }
  })

  it('adds Chinese originals once and preserves user account names', () => {
    expect(formatProviderLabel('deepseek', 'DeepSeek', 'zh')).toBe('DeepSeek（深度求索）')
    expect(formatProviderLabel('dashscope', 'Aliyun DashScope', 'zh')).toBe('Aliyun DashScope（阿里云百炼）')
    expect(formatProviderLabel('deepseek', 'DeepSeek（深度求索）', 'zh')).toBe('DeepSeek（深度求索）')
    expect(formatConfiguredProviderName('minimax', 'MiniMax', 'zh')).toBe('MiniMax（稀宇科技）')
    expect(formatConfiguredProviderName('deepseek', 'My study account', 'zh')).toBe('My study account')
    expect(formatProviderLabel('openai', 'OpenAI', 'zh')).toBe('OpenAI')
  })

  it('omits Chinese branding in every non-Chinese UI locale without altering custom names', () => {
    for (const language of ['en', 'ja']) {
      expect(formatProviderLabel('deepseek', 'DeepSeek', language)).toBe('DeepSeek')
      expect(formatProviderLabel('deepseek', 'DeepSeek（深度求索）', language)).toBe('DeepSeek')
      expect(formatConfiguredProviderName('minimax', 'MiniMax（稀宇科技）', language)).toBe('MiniMax')
      expect(formatConfiguredProviderName('deepseek', '我的学习账号（深度求索）', language)).toBe('我的学习账号（深度求索）')
    }
    expect(formatProviderLabel('deepseek', 'DeepSeek', 'zh-CN')).toBe('DeepSeek（深度求索）')
  })
})
