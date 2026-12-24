// Modified by the Gradus project, 2026.
import { scopedUrl } from '@/lib/workspace-scope'
import type { MasteryTopic } from '@/lib/learning-api'
import type { SessionSummary } from '@/lib/session-api'
import {
  masteryTopicRoute,
  practiceRoute,
} from '@/lib/learning-routes'
import { masteryPathIdOf } from '@/lib/mastery-session'
import { sessionWorkspaceId } from '@/lib/session-api'

export type LearningKind = 'mastery' | 'practice'
export type Located<T> = T & { content_workspace_id?: string; content_workspace_name?: string }
export interface LearningSources {
  mastery: Located<MasteryTopic>[]
  practice?: Located<{ id: number; question: string; created_at: number; updated_at: number }>[]
}
export interface LearningActivity {
  key: string
  kind: LearningKind
  title: string
  href: string
  updatedAt: number
  createdAt: number
  progress?: number
}
/** Every activity across the surfaces, newest first. Archived paths are not work in progress. */
export function allLearningActivity(sources: LearningSources): LearningActivity[] {
  return [
    ...(sources.practice ?? []).map(entry => ({
      key: `practice:${entry.content_workspace_id || ''}:${entry.id}`,
      kind: 'practice' as const,
      title: entry.question,
      href: scopedUrl(
        practiceRoute(new URLSearchParams({ question: String(entry.id) }), ''),
        entry.content_workspace_id || ''
      ),
      updatedAt: entry.updated_at || entry.created_at,
      createdAt: entry.created_at || entry.updated_at,
    })),
    ...sources.mastery
      .filter(topic => topic.metadata.status === 'active')
      .map(topic => ({
        key: `topic:${topic.content_workspace_id || ''}:${topic.path_id}`,
        kind: 'mastery' as const,
        title: topic.name || topic.metadata.goal,
        href: scopedUrl(masteryTopicRoute(topic.path_id, ''), topic.content_workspace_id || ''),
        updatedAt: topic.updated_at,
        createdAt: topic.metadata.created_at || topic.updated_at,
        progress: topic.map.counts.total ? topic.map.counts.mastered / topic.map.counts.total : 0,
      })),
  ].sort((a, b) => b.updatedAt - a.updatedAt || a.key.localeCompare(b.key))
}
/**
 * The learning record a conversation was held in — its path, collection or
 * book — keyed like ``allLearningActivity``, or null for one that names none.
 * The same links its route follows, so a conversation is filed exactly where
 * clicking it would take you.
 */
export function learningRecordKeyOf(session: SessionSummary): string | null {
  const workspace = sessionWorkspaceId(session)
  const pathId = masteryPathIdOf(session)
  if (pathId) return `topic:${workspace}:${pathId}`
  return null
}

/**
 * Learning conversations filed under the records they belong to. A
 * conversation whose record is not listed (an archived path, a deleted
 * collection) stands on its own rather than disappearing with it.
 */
export function fileLearningSessions(records: readonly LearningActivity[], sessions: readonly SessionSummary[]) {
  const keys = new Set(records.map(record => record.key))
  const children = new Map<string, SessionSummary[]>()
  const loose: SessionSummary[] = []
  for (const session of sessions) {
    if (keys.has(`session:${sessionWorkspaceId(session)}:${session.session_id}`)) continue
    const key = learningRecordKeyOf(session)
    if (key && keys.has(key)) children.set(key, [...(children.get(key) ?? []), session])
    else loose.push(session)
  }
  return { children, loose }
}

export function recentLearningActivity(sources: LearningSources): LearningActivity[] {
  return allLearningActivity(sources).slice(0, 6)
}
/**
 * What each surface holds right now: how much, and the one piece of it the
 * learner touched last. The hub's surface cards lead with that title, so a
 * surface they already use names their own work rather than a bare count.
 */
export function learningSurfaceStats(
  sources: LearningSources
): Record<LearningKind, { count: number; latest?: LearningActivity }> {
  const stats: Record<LearningKind, { count: number; latest?: LearningActivity }> = {
    mastery: { count: 0 },
    practice: { count: 0 },
  }
  // Sorted newest first, so the first activity seen for a kind is its latest.
  for (const activity of allLearningActivity(sources)) {
    const stat = stats[activity.kind]
    stat.count += 1
    stat.latest ??= activity
  }
  return stats
}
export function learningTodos(sources: LearningSources) {
  return {
    reviews: sources.mastery.filter(
      topic => topic.metadata.status === 'active' && topic.reviews.some(review => review.due)
    ),
  }
}
