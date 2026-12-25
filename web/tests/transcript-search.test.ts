// Modified by the Gradus project, 2026.
import assert from 'node:assert/strict'
import test from 'node:test'

import type { MessageItem } from '../features/chat/ChatStateAdapter'
import type { StreamEvent } from '../features/chat/model/protocol'
import {
  buildChatSearchCues,
  stepTranscriptMatch,
  transcriptMatchIndexes,
} from '../lib/transcript-search'

const cues = [
  { text: 'Fourier transform' },
  { text: 'A geometric interpretation' },
  { text: 'Inverse FOURIER transform' },
]

test('transcript search is trimmed and case-insensitive', () => {
  assert.deepEqual(transcriptMatchIndexes(cues, '  fourier '), [0, 2])
  assert.deepEqual(transcriptMatchIndexes(cues, 'geometric'), [1])
  assert.deepEqual(transcriptMatchIndexes(cues, ''), [])
})

test('transcript match navigation wraps in both directions', () => {
  assert.equal(stepTranscriptMatch(-1, 3, 1), 0)
  assert.equal(stepTranscriptMatch(-1, 3, -1), 2)
  assert.equal(stepTranscriptMatch(2, 3, 1), 0)
  assert.equal(stepTranscriptMatch(0, 3, -1), 2)
  assert.equal(stepTranscriptMatch(0, 0, 1), -1)
})

const branch = (): MessageItem[] => [
  { id: 1, role: 'user', content: 'Show the example', parentMessageId: null },
  {
    id: 2,
    role: 'assistant',
    content: "Before:\n```python\nprint('needle')\n```\nAfter",
    parentMessageId: 1,
  },
  {
    id: 3,
    role: 'assistant',
    content: 'Planning abandoned.',
    draftNotice: { kind: 'draft_abandoned', pathId: 'synthetic', version: 0 },
    parentMessageId: 2,
  },
  { id: 4, role: 'user', content: 'Next question', parentMessageId: 3 },
]

test('search indexes fenced code that is visible in the transcript', () => {
  const cues = buildChatSearchCues(branch())
  const matches = transcriptMatchIndexes(cues, 'needle')
  assert.equal(matches.length, 1)
  assert.equal(cues[matches[0]].key, 'm2')
  assert.match(cues[matches[0]].text, /print\('needle'\)/)
})

test('search ignores draft-notice rows that have no jump anchor', () => {
  const cues = buildChatSearchCues(branch())
  assert.deepEqual(
    cues.map((cue) => cue.key),
    ['m1', 'm2', 'm4'],
  )
  assert.deepEqual(transcriptMatchIndexes(cues, 'Planning abandoned'), [])
})

test('search ignores synthesised quiz rows that render no bubble', () => {
  const transcript: MessageItem[] = [
    { id: 1, role: 'user', content: 'Quiz me', parentMessageId: null },
    { id: 2, role: 'assistant', content: 'Here you go.', parentMessageId: 1 },
    {
      id: 3,
      role: 'user',
      content: '[Quiz Performance] 3/5 correct',
      parentMessageId: 2,
    },
    { id: 4, role: 'assistant', content: 'Review these.', parentMessageId: 3 },
  ]

  const cues = buildChatSearchCues(transcript)
  // ``UserMessage`` returns null for this row, so it has no anchor to jump to.
  assert.deepEqual(
    cues.map((cue) => cue.key),
    ['m1', 'm2', 'm4'],
  )
  assert.deepEqual(transcriptMatchIndexes(cues, 'Quiz Performance'), [])
  assert.deepEqual(transcriptMatchIndexes(cues, 'Review'), [2])
})

function researchEvent(
  type: StreamEvent['type'],
  options: Partial<StreamEvent> = {},
): StreamEvent {
  return { type, source: 'deep_research', ...options } as StreamEvent
}

test('a deep research follow-up is searched through the bubble it merges into', () => {
  const transcript: MessageItem[] = [
    { id: 10, role: 'user', content: 'Research Fourier', parentMessageId: null },
    {
      id: 11,
      role: 'assistant',
      capability: 'deep_research',
      content: 'Outline preview',
      parentMessageId: 10,
      events: [
        researchEvent('result', { metadata: { outline_preview: true } }),
      ],
    },
    {
      id: 12,
      role: 'assistant',
      capability: 'deep_research',
      content: 'Follow-up preamble',
      parentMessageId: 11,
      events: [
        researchEvent('stage_start', { stage: 'researching' }),
        researchEvent('result', {
          metadata: {
            response: '# Report\n\n## 1. Introduction\n\nThe needle report.',
          },
        }),
      ],
    },
    { id: 13, role: 'user', content: 'Thanks', parentMessageId: 12 },
  ]

  const cues = buildChatSearchCues(transcript)
  // The follow-up has no DOM row, so it must not become a cue of its own.
  assert.deepEqual(
    cues.map((cue) => cue.key),
    ['m10', 'm11', 'm13'],
  )
  const matches = transcriptMatchIndexes(cues, 'needle')
  assert.equal(matches.length, 1)
  assert.equal(cues[matches[0]].key, 'm11')
})

test('a report that has not begun does not show the text of its outline', () => {
  const outline: MessageItem = {
    id: 11, role: 'assistant', capability: 'deep_research', content: 'Outline preview',
    parentMessageId: null, events: [researchEvent('result', { metadata: { outline_preview: true } })],
  }
  const report: MessageItem = {
    id: 12, role: 'assistant', capability: 'deep_research', content: '', parentMessageId: 11, events: [],
  }
  const texts = (...transcript: MessageItem[]) =>
    buildChatSearchCues(transcript).map((cue) => cue.text)
  assert.deepEqual(texts(outline), ['Outline preview'])
  assert.deepEqual(texts(outline, report), [])
})
