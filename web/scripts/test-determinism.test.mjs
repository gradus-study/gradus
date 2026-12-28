// MIT-licensed project file (not derived from DeepTutor sources).
// Run by CI web alongside the changed-line gate; no browser or vitest workers needed.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ESLint } from 'eslint'

process.env.GRADUS_TEST_DETERMINISM = '1'
const eslint = new ESLint()
const rules = new Set([
  'no-restricted-syntax',
  'no-restricted-properties',
  'test-determinism/require-disable-reason',
])
async function check(source, filePath = 'tests/determinism-probe.spec.ts') {
  const [result] = await eslint.lintText(source, { filePath })
  assert.equal(result.fatalErrorCount, 0, JSON.stringify(result.messages))
  return {
    messages: [
      ...result.messages,
      ...result.suppressedMessages.filter(
        issue => issue.ruleId === 'test-determinism/require-disable-reason'
      ),
    ].filter(issue => rules.has(issue.ruleId)),
    suppressed: result.suppressedMessages.filter(issue => rules.has(issue.ruleId)),
  }
}

for (const [source, help] of [
  ['await new Promise(r => setTimeout(r, 50))', 'findBy*'],
  ['setTimeout(callback, delay)', 'vi.useFakeTimers'],
  ['window.setTimeout(callback, 50)', 'vi.useFakeTimers'],
  ['globalThis.setTimeout(callback, 50)', 'vi.useFakeTimers'],
  ['setInterval(callback, 50)', 'vi.useFakeTimers'],
  ['Date.now()', 'vi.setSystemTime'],
  ['new Date()', 'vi.setSystemTime'],
  ['Math.random()', 'fixed'],
  ['performance.now()', 'vi.useFakeTimers'],
  ['crypto.randomUUID()', 'fixed'],
]) {
  test(`rejects ${source} with an actionable diagnostic`, async () => {
    const { messages } = await check(source)
    assert.equal(messages.length, 1)
    assert.equal(messages[0].severity, 2)
    assert.equal(messages[0].line, 1)
    assert.ok(messages[0].message.includes(help), messages[0].message)
  })
}

for (const source of [
  'await new Promise(r => setTimeout(r, 0))',
  'setTimeout(callback)',
  'new Date("2026-01-01")',
  'vi.useFakeTimers(); await new Promise(r => setTimeout(r, 50))',
  'await new Promise(r => setTimeout(r, 50)); vi.useFakeTimers()',
]) {
  test(`allows ${source}`, async () => {
    assert.deepEqual((await check(source)).messages, [])
  })
}

test('fake timer comments and strings cannot exempt real waits', async () => {
  const { messages } = await check(
    '// vi.useFakeTimers()\n"vi.useFakeTimers()"; setTimeout(callback, 50)'
  )
  assert.equal(messages.length, 1)
  assert.equal(messages[0].line, 2)
})

for (const file of ['core/determinism-probe.ts', 'tests/e2e/determinism-probe.test.ts']) {
  test(`does not restrict production or Playwright file ${file}`, async () => {
    assert.deepEqual(
      (await check('setTimeout(callback, 50); Date.now(); Math.random()', file)).messages,
      []
    )
  })
}

for (const file of ['lib/reader/probe.spec.ts', 'features/ui-layout/tm/reader/probe.spec.tsx']) {
  test(`covers colocated vitest file ${file}`, async () => {
    assert.equal((await check('Date.now()', file)).messages.length, 1)
  })
}

test('reasoned disable is honored and ESLint exposes missing justification', async () => {
  const allowed = await check(
    '// eslint-disable-next-line no-restricted-properties -- Tests the real clock boundary.\nDate.now()'
  )
  assert.deepEqual(allowed.messages, [])
  assert.equal(
    allowed.suppressed[0].suppressions[0].justification,
    'Tests the real clock boundary.'
  )
  const missing = await check('// eslint-disable-next-line no-restricted-properties\nDate.now()')
  assert.equal(missing.suppressed[0].suppressions[0].justification, '')
  assert.equal(missing.messages.length, 1)
  assert.equal(missing.messages[0].line, 1)
  assert.ok(missing.messages[0].message.includes('-- <reason>'))
})

test('requires reasons on unused or file-wide determinism disables', async () => {
  for (const source of [
    '// eslint-disable-next-line no-restricted-properties\nconst fixed = 1',
    '/* eslint-disable no-restricted-properties */\nDate.now()',
    '/* eslint-disable */\nDate.now()',
    '// eslint-disable-next-line no-restricted-properties -- \nDate.now()',
  ]) {
    const { messages } = await check(source)
    assert.equal(messages.length, 1)
    assert.equal(messages[0].ruleId, 'test-determinism/require-disable-reason')
    assert.equal(messages[0].line, 1)
  }
})

test('ignores unrelated disables and strings resembling directives', async () => {
  const { messages } = await check(
    '// eslint-disable-next-line no-console\nconsole.log(`\n// eslint-disable-next-line no-restricted-properties\n`)'
  )
  assert.deepEqual(messages, [])
})
