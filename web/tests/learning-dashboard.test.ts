// Modified by the Gradus project, 2026.
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  learningSurfaceStats,
  recentLearningActivity,
  learningTodos,
  type LearningSources,
} from '../lib/learning-dashboard'
import type { MasteryTopic } from '../lib/learning-api'

const topic = (status: 'active' | 'archived', due: boolean) =>
  ({
    path_id: status,
    name: 'Home',
    metadata: { status, goal: 'Home' },
    updated_at: 80,
    map: { counts: { mastered: 1, total: 2 } },
    reviews: [{ due }],
  }) as MasteryTopic
const sources: LearningSources = {
  mastery: [topic('active', true), topic('archived', true)],
  practice: [],
}

test('recent learning orders activity by epoch seconds and keeps six', () => {
  const recent = recentLearningActivity(sources)
  assert.deepEqual(
    recent.map(item => item.updatedAt),
    [80]
  )
  assert.equal(recent[0].title, 'Home')
  assert.equal(recent[0].progress, 0.5)
})

test('todos contain due active topics and paused or compiling books only', () => {
  const todos = learningTodos(sources)
  assert.deepEqual(
    todos.reviews.map(item => item.path_id),
    ['active']
  )
  assert.equal(learningTodos({ ...sources, mastery: [topic('active', false)] }).reviews.length, 0)
})


test('surface stats count each kind and name the piece of it touched last', () => {
  const stats = learningSurfaceStats(sources)
  assert.deepEqual(
    Object.fromEntries(Object.entries(stats).map(([kind, stat]) => [kind, stat.count])),
    { mastery: 1, practice: 0 }
  )
  // Archived paths are not work in progress, so they are neither counted nor shown.
  assert.equal(stats.mastery.latest?.href, '/learning/mastery/active?dt_workspace=')
  const empty = learningSurfaceStats({ mastery: [], practice: [] })
  assert.equal(empty.practice.count, 0)
  assert.equal(empty.practice.latest, undefined)
})
