// MIT-licensed project file (not derived from DeepTutor sources).
import type { AcademicMetadata } from '@/lib/academic-api'

export const ACADEMIC_METADATA: AcademicMetadata = {
  mastery_thresholds: {
    started_above: 0,
    knowledge_point_familiar_min: 0.5,
    module_familiar_ratio: 0.5,
    module_mastered_ratio: 1,
  },
  subjects: [
    { value: 'math', label: 'Mathematics', sub_disciplines: [] },
    { value: 'cs', label: 'Computer science', sub_disciplines: [] },
    { value: 'engineering', label: 'Engineering', sub_disciplines: [] },
    { value: 'physics', label: 'Physics', sub_disciplines: [] },
    { value: 'chemistry', label: 'Chemistry', sub_disciplines: [] },
    {
      value: 'medical',
      label: 'Medicine',
      sub_disciplines: [
        { value: 'physiology', label: 'Physiology' },
        { value: 'molecular', label: 'Molecular biology' },
        { value: 'clinical', label: 'Clinical medicine' },
        { value: 'anatomy', label: 'Anatomy' },
        { value: 'evidence', label: 'Evidence-based medicine' },
      ],
    },
    { value: 'other', label: 'Other subject', sub_disciplines: [] },
  ],
  create_subjects: ['math', 'physics', 'cs', 'engineering', 'medical'],
}
