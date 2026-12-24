// MIT-licensed project file (not derived from DeepTutor sources).
import { vi } from 'vitest'

// Consumer suites use ready metadata; academic-metadata.spec exercises the loading lifecycle.
vi.mock('@/hooks/useAcademicMetadata', async () => {
  const { ACADEMIC_METADATA } = await import('./academic-metadata')
  const { useTranslation } = await import('react-i18next')
  return {
    useAcademicMetadata: () => ({ data: ACADEMIC_METADATA, failed: false, retry: vi.fn() }),
    useDisciplineLabel: () => {
      const { t } = useTranslation()
      return (value: string) => {
        const label = ACADEMIC_METADATA.subjects.find(subject => subject.value === value)?.label
        return label ? t(label) : value
      }
    },
  }
})
