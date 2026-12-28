// MIT-licensed project file (not derived from DeepTutor sources).
// With a phone keyboard open the new-conversation composer and the
// side Compose panel sit on the visible area's bottom edge, and scrolling does
// not change the editor's height. The keyboard is simulated by replacing
// `window.visualViewport` with one whose height the test sets: headless
// browsers have no on-screen keyboard, and iOS leaves the layout viewport tall
// while shrinking the visual one, which is the case being tested.
import { devices, expect, test, type Page } from '@playwright/test'
import { writeFileSync, mkdirSync } from 'node:fs'
import { resolve } from 'node:path'

import { sourceModuleInventory } from './fixtures/modules'
import { UI_LAYOUT_STORAGE_KEY } from '../../lib/ui-layout'

const { defaultBrowserType: _ignoredBrowser, ...IPHONE_13 } = devices['iPhone 13']
const WIDTH = IPHONE_13.viewport.width
const HEIGHT = IPHONE_13.viewport.height
const KEYBOARD = 336
const SHOTS = process.env.KEYBOARD_SHOTS_DIR
const PHASE = process.env.KEYBOARD_SHOTS_PHASE ?? 'run'

test.use({
  // CI uses the browser Playwright installs; a machine with a different build can point at its own.
  launchOptions: process.env.PW_CHROMIUM_PATH ? { executablePath: process.env.PW_CHROMIUM_PATH } : {},
  ...IPHONE_13,
})

async function mockApp(page: Page) {
  await page.addInitScript(layoutKey => {
    localStorage.setItem('deeptutor-theme', 'dark')
    localStorage.setItem('deeptutor-language', 'zh')
    localStorage.setItem(layoutKey, 'tm')
    // A visual viewport the test drives.
    const listeners: Record<string, Array<() => void>> = {}
    const viewport = {
      height: window.innerHeight,
      width: window.innerWidth,
      offsetTop: 0,
      offsetLeft: 0,
      pageTop: 0,
      pageLeft: 0,
      scale: 1,
      addEventListener: (type: string, fn: () => void) => {
        ;(listeners[type] ??= []).push(fn)
      },
      removeEventListener: (type: string, fn: () => void) => {
        listeners[type] = (listeners[type] ?? []).filter(item => item !== fn)
      },
    }
    Object.defineProperty(window, 'visualViewport', { value: viewport, configurable: true })
    ;(window as unknown as Record<string, unknown>).__setViewport = (
      height: number,
      offsetTop: number,
      type: 'resize' | 'scroll'
    ) => {
      viewport.height = height
      viewport.offsetTop = offsetTop
      for (const fn of listeners[type] ?? []) fn()
    }
  }, UI_LAYOUT_STORAGE_KEY)
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname
    const json = (payload: unknown) => route.fulfill({ status: 200, json: payload })
    if (path === '/api/modules') return json(sourceModuleInventory)
    if (path === '/api/auth/status') return json({ enabled: false, authenticated: true, is_admin: true })
    if (path === '/api/settings/page-customization')
      return json({
        chat: {
          hidden_modes: [],
          controls: { skills: true, mcp: true, preferences: true, voice: true },
        },
        learning: { hidden_features: [] },
      })
    if (path === '/api/settings/ui' || path === '/api/settings')
      return json({
        ui: { theme: 'dark', language: 'zh', response_language: 'zh' },
        providers: { llm: [] },
        catalog: { version: 1, connections: [], services: {} },
      })
    if (path === '/api/sessions') return json({ sessions: [] })
    if (path === '/api/settings/llm-options') return json({ options: [], active: null })
    if (path === '/api/system/status') return json({ backend: { status: 'online' } })
    if (path === '/api/task-board')
      return json({ cards: [], session_links: [], colors: { todo: '#2563eb', doing: '#a16207', done: '#15803d' }, revision: 0 })
    if (path.includes('workspaces')) return json({ workspaces: [], active_workspace_id: '' })
    if (path.includes('organization')) return json({ workspace_id: '', folder_id: null, tags: [], pinned: false })
    if (path.includes('capabilities')) return json({ capabilities: [] })
    if (path.includes('tools')) return json({ tools: [] })
    if (path.includes('knowledge')) return json({ knowledge_bases: [] })
    if (path.includes('folders')) return json({ folders: [] })
    if (path.includes('tags')) return json({ tags: [] })
    if (path.includes('activities')) return json({ activities: [] })
    if (path.includes('learning-index')) return json({ sources: {}, failed: [] })
    if (path.includes('health')) return json({ status: 'ok' })
    if (path.includes('settings')) return json({})
    return route.fulfill({ status: 404, json: {} })
  })
}

type Driver = (height: number, offsetTop: number, type: string) => void

async function setViewport(page: Page, height: number, offsetTop: number, type: 'resize' | 'scroll') {
  await page.evaluate(
    ([h, top, kind]) =>
      (window as unknown as { __setViewport: Driver }).__setViewport(h as number, top as number, kind as string),
    [height, offsetTop, type] as const
  )
}

/** The keyboard opens; with KEYBOARD_BASELINE the shell ignores it, for comparison. */
async function openKeyboard(page: Page) {
  if (process.env.KEYBOARD_BASELINE) {
    await page.addStyleTag({
      content:
        'html{--app-vvh:100dvh!important}html [data-composer-spacer]{flex-grow:1.4!important;transition:none!important}',
    })
  }
  await setViewport(page, HEIGHT - KEYBOARD, 0, 'resize')
  await expect(page.locator('html')).toHaveAttribute('data-keyboard', 'open')
}

async function shot(page: Page, name: string) {
  if (!SHOTS) return
  mkdirSync(SHOTS, { recursive: true })
  await page.screenshot({ path: resolve(SHOTS, `${PHASE}_${name}.png`) })
}

function record(name: string, value: unknown) {
  if (!SHOTS) return
  mkdirSync(SHOTS, { recursive: true })
  writeFileSync(resolve(SHOTS, `${PHASE}_${name}.txt`), JSON.stringify(value))
}

const VISIBLE_BOTTOM = HEIGHT - KEYBOARD

async function assertShellLocked(page: Page) {
  const state = await page.evaluate(() => {
    const shell = document.querySelector('[data-app-shell]') as HTMLElement | null
    const scrolling = document.scrollingElement ?? document.documentElement
    return {
      position: shell ? getComputedStyle(shell).position : null,
      scrollHeight: scrolling.scrollHeight,
      innerHeight: window.innerHeight,
      htmlOverflow: getComputedStyle(document.documentElement).overflow,
      bodyOverflow: getComputedStyle(document.body).overflow,
    }
  })
  expect(state.position).toBe('fixed')
  expect(state.scrollHeight).toBeLessThanOrEqual(state.innerHeight)
  expect(state.htmlOverflow).toBe('hidden')
  expect(state.bodyOverflow).toBe('hidden')
}

test('home composer sits on the keyboard edge and shell stays fixed', async ({ page }) => {
  await mockApp(page)
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.getByRole('textbox').first()).toBeVisible({ timeout: 90_000 })
  await shot(page, 'home_closed')
  await openKeyboard(page)
  await assertShellLocked(page)
  await shot(page, 'home_keyboard')
  const box = await page.locator('.dt-composer-surface').first().boundingBox()
  expect(box).not.toBeNull()
  const gap = VISIBLE_BOTTOM - (box!.y + box!.height)
  record('home_gap', { gap })
  expect(gap, 'composer bottom to visible bottom').toBeLessThanOrEqual(24)
  expect(gap).toBeGreaterThanOrEqual(-1)

  // Offset updates keep the fixed shell locked without making the document taller.
  for (const offset of [0, 12, 24, 0]) {
    await setViewport(page, VISIBLE_BOTTOM, offset, 'scroll')
    await expect.poll(async () => {
      const shell = page.locator('[data-app-shell]')
      return {
        position: await shell.evaluate(element => getComputedStyle(element).position),
        htmlOverflow: await page.locator('html').evaluate(element => getComputedStyle(element).overflow),
        bodyOverflow: await page.locator('body').evaluate(element => getComputedStyle(element).overflow),
      }
    }).toEqual({ position: 'fixed', htmlOverflow: 'hidden', bodyOverflow: 'hidden' })
    await assertShellLocked(page)
  }

  await setViewport(page, HEIGHT, 0, 'resize')
  await expect(page.locator('html')).not.toHaveAttribute('data-keyboard', 'open')
  const closedState = await page.evaluate(() => {
    const shell = document.querySelector('[data-app-shell]') as HTMLElement | null
    if (!shell) return null
    const style = getComputedStyle(shell)
    return { position: style.position, transform: style.transform }
  })
  expect(closedState).toEqual({ position: 'fixed', transform: 'none' })
})

test('side Compose panel fills the visible area and keeps its size while scrolling', async ({ page }) => {
  await mockApp(page)
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.getByRole('textbox').first()).toBeVisible({ timeout: 90_000 })
  await page.getByRole('button', { name: 'Expand editor' }).click()
  const panel = page.locator('[data-compose-tab]')
  await expect(panel).toBeVisible()
  await shot(page, 'panel_closed')
  await openKeyboard(page)
  await assertShellLocked(page)
  await shot(page, 'panel_keyboard')
  const bar = page.locator('[data-compose-action-bar]')
  const barBox = await bar.boundingBox()
  expect(barBox).not.toBeNull()
  const gap = VISIBLE_BOTTOM - (barBox!.y + barBox!.height)
  record('panel_gap', { gap })
  expect(gap, 'action bar bottom to visible bottom').toBeLessThanOrEqual(24)
  expect(gap).toBeGreaterThanOrEqual(-1)

  // Dragging the page under the keyboard moves the visual viewport's offset
  // frame by frame; the editor's height must not follow it and the shell stays fixed.
  const editor = panel.locator('> div').first()
  const heights = new Set<number>()
  for (const offset of [0, 6, 14, 3, 22, 9, 0]) {
    await setViewport(page, VISIBLE_BOTTOM, offset, 'scroll')
    let height = 0
    await expect.poll(async () => {
      const rect = await editor.boundingBox()
      height = rect ? Math.round(rect.height) : 0
      return height
    }).toBeGreaterThan(0)
    await assertShellLocked(page)
    heights.add(height)
  }
  record('panel_heights', [...heights])
  expect([...heights], 'editor height while scrolling').toHaveLength(1)
})
