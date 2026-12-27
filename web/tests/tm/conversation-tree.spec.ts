// MIT-licensed project file (not derived from DeepTutor sources).
// Conversation filing, calendar buckets and outline selection.
import { describe, expect, it } from 'vitest'
import type { CourseMap } from '@/lib/course-map-api'
import { buildConversationTree, dayBucket, latestOutlineSession } from '@/features/ui-layout/tm/conversation-tree'
import { chat, course, filed, NOW, seconds } from '@/tests/helpers/tm-shell-state'

describe('conversation tree', () => {
  const map: CourseMap = {
    courses: [course('c1', '高等数学'), course('c2', '生理学', { path_status: 'designing' }), course('c3', '旧课', { status: 'archived' })],
    sessions: { a: filed('c1'), b: filed('c1'), old: filed('c3'), pinnedInCourse: filed('c1') },
  }
  const sessions = [
    chat('a', '极限', 0),
    chat('b', '导数', 3),
    chat('old', '归档课程的对话', 0),
    chat('pinnedInCourse', '置顶的课程对话', 1, { pinned: true }),
    chat('loose', '随便问问', 0),
    chat('archived', '已归档', 0, { archived: true }),
    chat('thread', '旁支', 0, { parent_session_id: 'loose' }),
    chat('ancient', '很久以前', 90),
  ]

  it('files each conversation once: pinned, then its course, then by day', () => {
    const tree = buildConversationTree(sessions, map, NOW)
    expect(tree.pinned.map(s => s.session_id)).toEqual(['pinnedInCourse'])
    expect(tree.courses.map(f => [f.course.name, f.sessions.map(s => s.session_id), f.planning])).toEqual([
      ['高等数学', ['a', 'b'], false],
      ['生理学', [], true],
    ])
    expect(tree.recent.map(g => [g.bucket, g.sessions.map(s => s.session_id)])).toEqual([
      ['today', ['loose']],
      ['earlier', ['ancient']],
    ])
  })

  it('leaves out archived courses with their conversations and threads', () => {
    const ids = (() => {
      const tree = buildConversationTree(sessions, map, NOW)
      return [...tree.pinned, ...tree.courses.flatMap(f => f.sessions), ...tree.recent.flatMap(g => g.sessions)].map(s => s.session_id)
    })()
    for (const hidden of ['old', 'archived', 'thread']) expect(ids).not.toContain(hidden)
  })

  it('without a course map every conversation is listed by day', () => {
    const tree = buildConversationTree(sessions, { courses: [], sessions: {} }, NOW)
    expect(tree.courses).toEqual([])
    expect(tree.recentCount).toBe(5)
  })

  it('pages the loose conversations but counts them all', () => {
    const many = Array.from({ length: 7 }, (_, i) => chat(`s${i}`, `对话 ${i}`, i))
    const tree = buildConversationTree(many, { courses: [], sessions: {} }, NOW, 3)
    expect(tree.recent.flatMap(g => g.sessions)).toHaveLength(3)
    expect(tree.recentCount).toBe(7)
  })

  it('buckets by calendar day', () => {
    expect(dayBucket(seconds(new Date(2026, 10, 15, 0, 1)), NOW)).toBe('today')
    expect(dayBucket(seconds(new Date(2026, 10, 14, 23, 59)), NOW)).toBe('yesterday')
    expect(dayBucket(seconds(new Date(2026, 10, 10)), NOW)).toBe('week')
    expect(dayBucket(seconds(new Date(2026, 9, 20)), NOW)).toBe('month')
    expect(dayBucket(seconds(new Date(2026, 5, 1)), NOW)).toBe('earlier')
  })

  it('finds the most recent listed outline conversation for a planning course', () => {
    const planningCourse = course('c2', '生理学', { path_status: 'designing' })
    const c2Map: CourseMap = {
      courses: [planningCourse],
      sessions: { o1: filed('c2'), o3: filed('c2'), s1: filed('c2') },
    }
    const list = [
      chat('o1', '大纲一', 3, { workspace_mode: 'mastery_path', mastery_path_id: 'p_c2', mastery_session_mode: 'outline' }),
      chat('o2', '置顶大纲', 1, { pinned: true, workspace_mode: 'mastery_path', mastery_path_id: 'p_c2', mastery_session_mode: 'outline' }),
      chat('o3', '已归档大纲', 0, { archived: true, mastery_path_id: 'p_c2', mastery_session_mode: 'outline' }),
      chat('s1', '学习', 0, { workspace_mode: 'mastery_path', mastery_path_id: 'p_c2', mastery_session_mode: 'study' }),
    ]
    expect(latestOutlineSession(planningCourse, list, c2Map)?.session_id).toBe('o2')
    expect(latestOutlineSession(planningCourse, [list[2], list[3]], c2Map)).toBeNull()
  })
})
