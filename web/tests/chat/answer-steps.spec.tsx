// MIT-licensed project file (not derived from DeepTutor sources).
// The steps behind an answer: read in full when the student opens them, and given up again.
import { act, render } from '@testing-library/react'
import { useLayoutEffect } from 'react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { ChatStateAdapterProvider, useChatStateAdapter } from '@/features/chat/ChatStateAdapter'
import { initI18n } from '@/i18n/init'
import { updateRecoveryPrincipal } from '@/core/account/recovery-principal'

initI18n('en')

type Json = Record<string, unknown>

let chat: ReturnType<typeof useChatStateAdapter>
function Page() {
  const current = useChatStateAdapter()
  useLayoutEffect(() => void (chat = current))
  return null
}

const step = (work: () => unknown) => act(async () => void (await work()))

// The first is a tool call, which is also shown while the steps are closed.
const did = (seq: number) => ({
  type: seq === 1 ? 'tool_call' : 'thinking',
  source: 'chat',
  stage: '',
  content: `Step ${seq}`,
  metadata: {},
  turn_id: 't',
  seq,
  timestamp: seq,
})
const answer = (id: number, parent: number, trace: Json = {}) => ({
  id,
  session_id: 's',
  role: 'assistant',
  content: `Answer ${id}`,
  attachments: [],
  created_at: id,
  events: [did(1)],
  parent_message_id: parent,
  trace: {
    turn_id: `t${id}`,
    total: 3,
    last_seq: 3,
    truncated: true,
    started_at: 10,
    ended_at: 21,
    ...trace,
  },
})
const question = (id: number, parent: number | null) => ({
  id,
  session_id: 's',
  role: 'user',
  content: `Question ${id}`,
  events: [],
  attachments: [],
  created_at: id,
  parent_message_id: parent,
})
/** Questions 1, 3, 5… each followed by its answer 2, 4, 6…, whose steps are not all there. */
const turns = (count: number) =>
  Array.from({ length: count }, (_, index) => index * 2).flatMap(before => [
    question(before + 1, before || null),
    answer(before + 2, before + 1),
  ])

const sessions: Record<string, Json> = {}
const page = (events: Json[], next: number | null = null) => ({
  turn_id: 't',
  events,
  total: 3,
  last_seq: 3,
  next_seq: next,
  complete: next === null,
})
/** What was asked of the server about steps, and how it answers. */
let reads: { url: string; signal?: AbortSignal | null }[] = []
let readSteps: (url: string) => unknown = () => page([did(1), did(2), did(3)])

async function answerRequest(url: string, init?: RequestInit) {
  if (url.includes('/events?')) {
    reads.push({ url, signal: init?.signal })
    return Response.json(await readSteps(url))
  }
  const id = /\/sessions\/(\w+)(\?|$)/.exec(url)?.[1]
  return Response.json((id && sessions[id]) || {})
}

const open = (id: string, messages: Json[], extra: Json = {}) => {
  sessions[id] = {
    id,
    session_id: id,
    title: '',
    status: 'completed',
    updated_at: 1,
    preferences: {},
    messages,
    ...extra,
  }
  return step(() => chat.loadSession(id))
}
/** How many steps each answer of the open conversation shows. */
const shown = () =>
  chat.state.messages.filter(({ role }) => role === 'assistant').map(({ events }) => events?.length)
/** A server that answers only when it is told to. */
function slowServer() {
  let release = () => {}
  const wait = new Promise<void>(resolve => void (release = resolve))
  readSteps = async () => {
    await wait
    return page([did(1), did(2), did(3)])
  }
  return () => step(release)
}

beforeEach(async () => {
  updateRecoveryPrincipal({ enabled: false, authenticated: true })
  localStorage.clear()
  sessionStorage.clear()
  reads = []
  readSteps = () => page([did(1), did(2), did(3)])
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) =>
    answerRequest(String(input), init)
  )
})
afterEach(() => void vi.unstubAllGlobals())

const renderPage = () => {
  render(
    <ChatStateAdapterProvider>
      <Page />
    </ChatStateAdapterProvider>
  )
}

it('reads the steps page by page, and shows the few there were again once closed', async () => {
  renderPage()
  readSteps = url => (url.includes('after_seq=0') ? page([did(1), did(2)], 2) : page([did(3)]))
  await open('s1', turns(1))
  const before = chat.state.messages[1]
  await step(() => chat.loadMessageTrace('s1', 2))

  expect(reads.map(({ url }) => /after_seq=\d+/.exec(url)?.[0])).toEqual([
    'after_seq=0',
    'after_seq=2',
  ])
  expect(chat.state.messages[1].events?.map(({ content }) => content)).toEqual([
    'Step 1',
    'Step 2',
    'Step 3',
  ])
  // The pages do not say how long the turn took, so what was known stays.
  expect(chat.state.messages[1].trace).toEqual({
    turn_id: 't',
    total: 3,
    last_seq: 3,
    truncated: false,
    started_at: 10,
    ended_at: 21,
  })
  await step(() => chat.loadMessageTrace('s1', 2))
  expect(reads).toHaveLength(2)

  await step(() => chat.releaseMessageTrace('s1', 2))
  expect(chat.state.messages[1].events?.map(({ content }) => content)).toEqual(['Step 1'])
  expect(chat.state.messages[1].trace).toEqual(before.trace)
})

it('does not read steps that are all there, or that are still being added', async () => {
  renderPage()
  await open('s1', [question(1, null), answer(2, 1, { total: 1, truncated: false })])
  await step(() => chat.loadMessageTrace('s1', 2))
  await open('s2', [question(1, null), answer(2, 1, { turn_id: null })])
  await step(() => chat.loadMessageTrace('s2', 2))

  expect(reads).toEqual([])
})

it('keeps the steps of five answers, and gives up those opened first', async () => {
  renderPage()
  await open('s1', turns(6))
  for (const id of [2, 4, 6, 8, 10]) await step(() => chat.loadMessageTrace('s1', id))
  expect(shown()).toEqual([3, 3, 3, 3, 3, 1])
  await step(() => chat.loadMessageTrace('s1', 12))
  expect(shown()).toEqual([1, 3, 3, 3, 3, 3])
})

it('gives up the steps of a conversation that is left', async () => {
  renderPage()
  await open('s1', turns(1))
  await step(() => chat.loadMessageTrace('s1', 2))
  await open('s2', turns(1))
  await step(() => chat.showCachedSession('s1'))
  expect(shown()).toEqual([1])
  await step(() => chat.loadMessageTrace('s1', 2))
  await step(() => chat.showCachedSession('s2'))
  await step(() => chat.showCachedSession('s1'))
  expect(shown()).toEqual([1])
})

it.each([
  ['closes them', () => chat.releaseMessageTrace('s1', 2)],
  ['leaves the conversation', () => chat.newSession()],
  [
    'changes account',
    () => updateRecoveryPrincipal({ enabled: true, authenticated: true, user_id: 'b' }),
  ],
])('stops reading steps when the student %s', async (_, leave) => {
  renderPage()
  await open('s1', turns(1))
  const answerNow = slowServer()
  await step(() => void chat.loadMessageTrace('s1', 2))
  await step(() => void chat.loadMessageTrace('s1', 2))
  expect(reads).toHaveLength(1)
  await step(leave)
  expect(reads[0].signal?.aborted).toBe(true)
  await answerNow()
  await step(() => chat.showCachedSession('s1'))

  expect(chat.state.messages.some(({ events }) => (events?.length ?? 0) > 1)).toBe(false)
})

it('can read steps again after the server failed', async () => {
  renderPage()
  const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
  readSteps = () => {
    throw new Error('offline')
  }
  await open('s1', turns(1))
  await step(() => chat.loadMessageTrace('s1', 2))
  expect(shown()).toEqual([1])
  expect(warn).toHaveBeenCalledOnce()
  warn.mockRestore()
  readSteps = () => page([did(1), did(2), did(3)])
  await step(() => chat.loadMessageTrace('s1', 2))

  expect(shown()).toEqual([3])
})

it('reads the steps afresh after the conversation itself was read again', async () => {
  renderPage()
  await open('s1', turns(1))
  await step(() => chat.loadMessageTrace('s1', 2))
  await step(() => chat.loadSession('s1'))
  expect(shown()).toEqual([1])
  await step(() => chat.loadMessageTrace('s1', 2))

  expect(shown()).toEqual([3])
  expect(reads).toHaveLength(2)
})
