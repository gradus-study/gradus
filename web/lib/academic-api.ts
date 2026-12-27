// MIT-licensed project file (not derived from DeepTutor sources).
import type { components } from '@/contracts/generated/api'
import { apiFetch, apiUrl } from '@/core/http/client'

export type AcademicMetadata = components['schemas']['AcademicMetadata']
export type MasteryThresholds = components['schemas']['MasteryDisplayThresholds']

const initial = { data: null as AcademicMetadata | null, failed: false }
let snapshot = initial
let inFlight: Promise<AcademicMetadata> | null = null
const listeners = new Set<() => void>()

export const getAcademicMetadataSnapshot = () => snapshot
export const getAcademicMetadataServerSnapshot = () => initial
export function subscribeAcademicMetadata(listener: () => void) {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function publish(next: typeof snapshot) {
  snapshot = next
  listeners.forEach(listener => listener())
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object'
}

function isSubjectLabel(value: unknown): boolean {
  return isRecord(value) && typeof value.value === 'string' && typeof value.label === 'string'
}

function isAcademicMetadata(value: unknown): value is AcademicMetadata {
  if (!isRecord(value)) return false
  const { subjects, create_subjects: createSubjects, mastery_thresholds: thresholds } = value
  return (
    Array.isArray(subjects) &&
    subjects.every(subject =>
      isRecord(subject) && isSubjectLabel(subject) &&
      Array.isArray(subject.sub_disciplines) && subject.sub_disciplines.every(isSubjectLabel)
    ) &&
    Array.isArray(createSubjects) &&
    createSubjects.every(code =>
      typeof code === 'string' && subjects.some(subject => subject.value === code)
    ) &&
    isRecord(thresholds) &&
    ['started_above', 'knowledge_point_familiar_min', 'module_familiar_ratio', 'module_mastered_ratio']
      .every(key => typeof thresholds[key] === 'number' && Number.isFinite(thresholds[key]))
  )
}

export function fetchAcademicMetadata(): Promise<AcademicMetadata> {
  if (inFlight) return inFlight
  if (snapshot.data) return Promise.resolve(snapshot.data)
  inFlight = apiFetch(apiUrl('/api/courses/metadata'))
    .then(async response => {
      if (!response.ok) throw new Error(`Academic metadata: ${response.status}`)
      const data: unknown = await response.json()
      if (!isAcademicMetadata(data)) throw new Error('Invalid academic metadata')
      publish({ data, failed: false })
      return data
    })
    .catch((error: unknown) => {
      publish({ data: null, failed: true })
      throw error
    })
    .finally(() => {
      inFlight = null
    })
  publish({ data: null, failed: false })
  return inFlight
}
