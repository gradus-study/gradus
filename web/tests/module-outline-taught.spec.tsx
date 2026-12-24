// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ModuleOutline } from '@/components/space/learning/ModuleOutline'
import type { MasteryTopic } from '@/lib/learning-api'

vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key, i18n: { language: 'en' } }) }))

const point = (id: string, teaching_state?: string) => ({
  id, name: `Point ${id}`, type: 'memory', prerequisite_ids: [], topic_source_ids: [], status: 'new' as const,
  mastery: 0, mastery_source: '' as const, override_note: '', ...(teaching_state === undefined ? {} : { teaching_state }),
})

const topic = {
  path_id: 'p1', name: 'Complex analysis', metadata: { goal: '' }, sources: [], path_revision: 1,
  next: { action: 'teach', knowledge_point_id: 'c', knowledge_point_name: 'Point c', knowledge_point_type: 'memory',
    status: 'new', gate: 'quantitative', mastery: 0, threshold: 0.9, reason: '', forgetting_risk: 0, pending_prompt: '', session_id: '' },
  map: { name: 'Complex analysis', counts: { mastered: 0, learning: 0, new: 6, total: 6 }, due_reviews: 0, complete: false,
    modules: [{ id: 'm1', name: 'Module one', objective: '', order: 0, mastered: 0, total: 6,
      knowledge_points: [point('a', 'taught'), point('b'), point('c', 'untaught'), point('d', 'taught_qa'), point('e', 'in_progress'), point('f', 'migration_pending')] }] },
  reviews: [], learner_profile: null, session_count: 0, updated_at: 0,
} as unknown as MasteryTopic

it('labels each teaching state and keeps the Next badge on the cursor', () => {
  render(<ModuleOutline topic={topic} revision={1} selectedId={null} zh={false} onSelect={() => {}} onOverride={async () => {}} />)
  const rows = screen.getAllByRole('button')
  expect(rows[0]).toHaveTextContent('Taught')
  expect(rows[1]).toHaveTextContent('Not taught')
  expect(rows[2]).toHaveTextContent('Not taught')
  expect(rows[2]).toHaveTextContent('Next')
  expect(rows[3]).toHaveTextContent('Taught through Q&A')
  expect(rows[4]).toHaveTextContent('Teaching in progress')
  expect(rows[5]).toHaveTextContent('Not ready')
  expect(rows[5]).not.toHaveTextContent('Not taught')
  expect(rows[0]).not.toHaveTextContent('Mastered')
})
