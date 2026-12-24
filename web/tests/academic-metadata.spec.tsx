// MIT-licensed project file (not derived from DeepTutor sources).
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { MasteryDots } from '@/features/ui-layout/tm/learning/MasteryDots'
import { knowledgePointLevel, moduleLevel } from '@/features/ui-layout/tm/learning/my-learning'
import { initI18n } from '@/i18n/init'
import { ACADEMIC_METADATA } from './fixtures/academic-metadata'

const api = vi.hoisted(() => ({ fetch: vi.fn() }))
const courses = vi.hoisted(() => ({ create: vi.fn(), lookup: vi.fn(), list: vi.fn() }))
vi.mock('@/lib/course-api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/lib/course-api')>()),
  createCourse: courses.create,
  lookupCourse: courses.lookup,
  listCourses: courses.list,
  getCourseSession: async () => ({ binding: null, course: null, proposals: [] }),
}))
vi.mock('@/lib/api', () => ({
  apiFetch: () =>
    api.fetch().then((data: typeof ACADEMIC_METADATA) => ({ ok: true, json: async () => data })),
  apiUrl: (path: string) => path,
}))

let DisciplineFields: typeof import('@/components/chat/home/CourseCreateForm').DisciplineFields
let CourseCreateForm: typeof import('@/components/chat/home/CourseCreateForm').CourseCreateForm
let SectionKnowledgePoints: typeof import('@/features/ui-layout/tm/learning/SectionKnowledgePoints').SectionKnowledgePoints
let useDisciplineLabel: typeof import('@/hooks/useAcademicMetadata').useDisciplineLabel

initI18n('en')

beforeEach(async () => {
  vi.resetModules()
  ;({ DisciplineFields, CourseCreateForm } = await import('@/components/chat/home/CourseCreateForm'))
  ;({ SectionKnowledgePoints } =
    await import('@/features/ui-layout/tm/learning/SectionKnowledgePoints'))
  ;({ useDisciplineLabel } = await import('@/hooks/useAcademicMetadata'))
  api.fetch.mockReset().mockResolvedValue(ACADEMIC_METADATA)
  courses.create.mockReset().mockResolvedValue({ course: { course_id: 'new', path_id: null } })
  courses.lookup.mockReset().mockResolvedValue({ exact: null, alias_hit: null, similar: [] })
  courses.list.mockReset().mockResolvedValue({ courses: [] })
})

function fields(creationOnly = false) {
  return render(
    <DisciplineFields
      discipline="medical"
      disciplineSub=""
      creationOnly={creationOnly}
      onDiscipline={vi.fn()}
      onDisciplineSub={vi.fn()}
    />
  )
}

function Label({ value }: { value: string }) {
  const label = useDisciplineLabel()
  return <span>{label(value)}</span>
}

describe('academic metadata consumers', () => {
  it('uses server labels, creation order and sub-disciplines', async () => {
    api.fetch.mockResolvedValue({
      ...ACADEMIC_METADATA,
      create_subjects: ['medical', 'astronomy'],
      subjects: [
        {
          value: 'medical',
          label: 'Server medicine',
          sub_disciplines: [{ value: 'new-field', label: 'Server field' }],
        },
        { value: 'astronomy', label: 'Server astronomy', sub_disciplines: [] },
      ],
    })
    fields(true)
    await screen.findByRole('option', { name: 'Server medicine' })
    expect(screen.getAllByRole('combobox')[0].querySelectorAll('option')).toHaveLength(3)
    expect(screen.getAllByRole('option').map(option => option.getAttribute('value'))).toEqual([
      '',
      'medical',
      'astronomy',
      '',
      'new-field',
    ])
    expect(screen.getByRole('option', { name: 'Server field' })).toBeInTheDocument()
  })

  it('retains the supplied discipline while waiting for metadata without inventing choices', async () => {
    let resolve!: (value: typeof ACADEMIC_METADATA) => void
    api.fetch.mockReturnValue(
      new Promise(done => {
        resolve = done
      })
    )
    fields()
    expect(screen.getByRole('combobox')).toBeDisabled()
    expect(screen.getAllByRole('option').map(option => option.getAttribute('value'))).toEqual(['', 'medical'])
    expect(screen.getByRole('combobox')).toHaveValue('medical')
    await act(async () => resolve(ACADEMIC_METADATA))
    expect(screen.getAllByRole('combobox')[0]).toBeEnabled()
  })

  it('retains only the supplied discipline on failure and supports an explicit retry', async () => {
    api.fetch.mockRejectedValueOnce(new Error('offline'))
    fields()
    await screen.findByRole('button', { name: 'Retry' })
    expect(screen.getByRole('combobox')).toBeDisabled()
    expect(screen.getAllByRole('option').map(option => option.getAttribute('value'))).toEqual(['', 'medical'])
    expect(screen.getByRole('combobox')).toHaveValue('medical')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await screen.findByRole('option', { name: 'Mathematics' })
    expect(api.fetch).toHaveBeenCalledTimes(2)
  })

  it.each(['loading', 'failed'] as const)(
    'creates with a server-suggested discipline while metadata is %s',
    async state => {
      if (state === 'loading') api.fetch.mockReturnValue(new Promise(() => {}))
      else api.fetch.mockRejectedValueOnce(new Error('offline'))
      const onDone = vi.fn()
      render(
        <CourseCreateForm
          sessionId="session"
          suggestedName="Geometry"
          suggestedDiscipline="math"
          onDone={onDone}
        />
      )
      if (state === 'failed') await screen.findByRole('button', { name: 'Retry' })
      expect(screen.getByRole('combobox')).toHaveValue('math')
      fireEvent.click(screen.getByRole('button', { name: 'New course' }))
      await waitFor(() => expect(onDone).toHaveBeenCalledOnce())
      expect(courses.create).toHaveBeenCalledExactlyOnceWith({
        discipline: 'math', canonical_name: 'Geometry', session_id: 'session',
      })
    }
  )

  it('keeps archived courses and existing-course choices usable with malformed metadata', async () => {
    api.fetch.mockResolvedValueOnce({ features: [] })
    const { ArchivedCourseRow } = await import('@/components/space/ArchiveRows')
    const { TopicCourseStep } = await import('@/components/space/learning/TopicCourseStep')
    const { CoursePickerDialog } = await import('@/components/chat/home/CoursePickerDialog')
    const course = {
      course_id: 'geometry', canonical_name: 'Geometry', discipline: 'math',
      updated_at: 1,
    } as import('@/lib/course-api').Course
    courses.list.mockResolvedValue({ courses: [course] })
    const restore = vi.fn()
    const choose = vi.fn()
    const view = render(
      <>
        <ArchivedCourseRow course={course} conversationCount={0} onRestore={restore} />
        <TopicCourseStep choice={{ kind: 'existing', course: null }} hasInput={false} onChange={choose} />
      </>
    )
    await screen.findAllByRole('button', { name: 'Retry' })
    fireEvent.click(screen.getByRole('button', { name: 'Restore course' }))
    expect(restore).toHaveBeenCalledWith(course)
    fireEvent.click(await screen.findByRole('button', { name: /Geometry/ }))
    expect(choose).toHaveBeenCalledWith({ kind: 'existing', course })
    view.unmount()
    render(<CoursePickerDialog open sessionId="session" bindingState="none" onClose={vi.fn()} />)
    expect(await screen.findByRole('button', { name: /Geometry/ })).toBeEnabled()
  })

  it('updates labels after loading and preserves unknown subject codes', async () => {
    render(
      <>
        <Label value="math" />
        <Label value="unknown" />
      </>
    )
    expect(await screen.findByText('Mathematics')).toBeInTheDocument()
    expect(screen.getByText('unknown')).toBeInTheDocument()
    expect(api.fetch).toHaveBeenCalledTimes(1)
  })

  it('recovers both mounted pickers after one shared retry', async () => {
    api.fetch.mockRejectedValueOnce(new Error('offline'))
    render(
      <>
        <DisciplineFields
          discipline=""
          disciplineSub=""
          onDiscipline={vi.fn()}
          onDisciplineSub={vi.fn()}
        />
        <DisciplineFields
          discipline=""
          disciplineSub=""
          onDiscipline={vi.fn()}
          onDisciplineSub={vi.fn()}
        />
      </>
    )
    const retries = await screen.findAllByRole('button', { name: 'Retry' })
    expect(retries).toHaveLength(2)
    expect(api.fetch).toHaveBeenCalledTimes(1)
    fireEvent.click(retries[1])
    expect(await screen.findAllByRole('option', { name: 'Mathematics' })).toHaveLength(2)
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument()
    expect(api.fetch).toHaveBeenCalledTimes(2)
  })

  it('lets a mastery view retry and updates an already mounted label consumer', async () => {
    api.fetch.mockRejectedValueOnce(new Error('offline'))
    render(
      <>
        <Label value="math" />
        <SectionKnowledgePoints
          id="recovery"
          module={{
            knowledge_points: [
              {
                id: 'p',
                name: 'Point',
                type: 'concept',
                prerequisite_ids: [],
                topic_source_ids: [],
                status: 'learning',
                mastery: 0.6,
                mastery_source: '',
                override_note: '',
              },
            ],
          }}
        />
      </>
    )
    const retry = await screen.findByRole('button', { name: 'Retry' })
    expect(screen.queryByLabelText('N/A')).not.toBeInTheDocument()
    fireEvent.click(retry)
    expect(await screen.findByText('Mathematics')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: 'Mastery 2/3' })).toBeInTheDocument()
    expect(screen.queryByLabelText('N/A')).not.toBeInTheDocument()
    expect(api.fetch).toHaveBeenCalledTimes(2)
  })

  it('uses supplied boundaries for both mastery consumers', () => {
    const thresholds = {
      ...ACADEMIC_METADATA.mastery_thresholds,
      knowledge_point_familiar_min: 0.7,
      module_familiar_ratio: 0.75,
    }
    const point = { status: 'learning' as const, mastery: 0.6 }
    expect(knowledgePointLevel(point, thresholds)).toBe(1)
    expect(knowledgePointLevel({ ...point, mastery: 0.7 }, thresholds)).toBe(2)
    expect(knowledgePointLevel({ status: 'mastered', mastery: 0.1 }, thresholds)).toBe(3)
    const section = { mastered: 2, total: 4, knowledge_points: [] }
    expect(moduleLevel(section, thresholds)).toBe(1)
    expect(moduleLevel({ ...section, mastered: 3 }, thresholds)).toBe(2)
    expect(moduleLevel({ ...section, mastered: 4 }, thresholds)).toBe(3)
    expect(moduleLevel({ ...section, total: 0 }, thresholds)).toBe(0)
  })

  it('updates knowledge-point dots from unavailable to the API-defined level', async () => {
    let resolve!: (value: typeof ACADEMIC_METADATA) => void
    api.fetch.mockReturnValue(
      new Promise(done => {
        resolve = done
      })
    )
    render(
      <SectionKnowledgePoints
        id="points"
        module={{
          knowledge_points: [
            {
              id: 'point',
              name: 'A learning point',
              type: 'concept',
              prerequisite_ids: [],
              topic_source_ids: [],
              status: 'learning',
              mastery: 0.6,
              mastery_source: '',
              override_note: '',
            },
          ],
        }}
      />
    )
    expect(screen.getByLabelText('N/A')).toHaveTextContent('—')
    await act(async () =>
      resolve({
        ...ACADEMIC_METADATA,
        mastery_thresholds: {
          ...ACADEMIC_METADATA.mastery_thresholds,
          knowledge_point_familiar_min: 0.7,
        },
      })
    )
    expect(screen.getByRole('img', { name: 'Mastery 1/3' })).toBeInTheDocument()
    expect(screen.queryByLabelText('N/A')).not.toBeInTheDocument()
  })

  it('does not label missing thresholds as zero mastery', () => {
    expect(knowledgePointLevel({ status: 'mastered', mastery: 1 })).toBeNull()
    expect(moduleLevel({ mastered: 1, total: 1, knowledge_points: [] })).toBeNull()
    render(<MasteryDots level={null} labelled />)
    expect(screen.getByLabelText('N/A')).toHaveTextContent('—')
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })
})
