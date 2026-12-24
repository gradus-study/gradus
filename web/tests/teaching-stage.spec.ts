// MIT-licensed project file (not derived from DeepTutor sources).
import { describe, expect, it } from 'vitest'
import { currentTeachingStage } from '@/features/chat/trace/selectors'
import type { StreamEvent } from '@/features/chat/model/protocol'

function status(stage: string, done = false): StreamEvent {
  return {
    type: 'progress',
    source: 'tm_mastery',
    stage,
    content: 'Unrelated description',
    metadata: { tm_event: 'status', tm_done: done },
    timestamp: 1,
  }
}

describe('explicit teaching stages', () => {
  it.each(['progress_review', 'planning', 'retrieval', 'writing', 'review', 'output'])(
    'uses %s independently of description text',
    stage => {
      expect(currentTeachingStage([status(stage)])).toBe(stage)
      expect(currentTeachingStage([{ ...status(stage), content: '正在审核和输出' }])).toBe(stage)
    }
  )

  it.each(['', 'tm_service', 'future'])('does not infer an unknown stage %j', stage => {
    expect(currentTeachingStage([{ ...status(stage), content: '正在撰写讲解内容' }])).toBeNull()
  })

  it('uses the latest status during replay and ignores other progress sources', () => {
    expect(
      currentTeachingStage([
        status('progress_review'),
        status('planning'),
        status('retrieval'),
        { ...status('output'), source: 'chat', metadata: {} },
      ])
    ).toBe('retrieval')
  })

  it('ends with the first event of academic affairs, which took the turn over', () => {
    const takenOver = { ...status('responding'), source: 'academic', metadata: {} }
    expect(currentTeachingStage([status('planning'), takenOver])).toBeNull()
  })

  it('clears the stage when its status is closed', () => {
    expect(currentTeachingStage([status('writing'), status('writing', true)])).toBeNull()
  })

  it.each(['content', 'done', 'error'] as const)('clears the stage on %s', type => {
    expect(currentTeachingStage([status('output'), { ...status('responding'), type }])).toBeNull()
  })
})
