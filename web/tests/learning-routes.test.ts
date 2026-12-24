// Modified by the Gradus project, 2026.
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  chatSessionRoute,
  learningChatRequest,
  learningChatRoute,
  masteryTopicRoute,
} from '../lib/learning-routes'

test('learning route builders encode resource identities once', () => {
  const id = '中文 /?#%'
  const encoded = encodeURIComponent(id)
  assert.equal(masteryTopicRoute(id), `/learning/mastery/${encoded}`)
  assert.equal(chatSessionRoute(id), `/chat/${encoded}`)
})

test('a new learning conversation is the chat page in learning mode', () => {
  assert.equal(learningChatRoute(), '/chat?mode=learning')
  const route = learningChatRoute({ pathId: '中文 /?#%', kind: 'outline' })
  const url = new URL(route, 'http://x')
  assert.equal(url.pathname, '/chat')
  assert.deepEqual(learningChatRequest(url.searchParams), { pathId: '中文 /?#%', kind: 'outline' })
  // Study is the default type and is not spelled out.
  assert.equal(learningChatRoute({ pathId: 'p', kind: 'study' }), '/chat?mode=learning&path=p')
  assert.equal(learningChatRequest(new URLSearchParams('')), null)
  assert.equal(learningChatRequest(new URLSearchParams('mode=other&path=p')), null)
  assert.deepEqual(learningChatRequest(new URLSearchParams('mode=learning')), { pathId: null, kind: 'study' })
})
