'use client'
// MIT-licensed project file (not derived from DeepTutor sources).

import { useTranslation } from 'react-i18next'
import { useAcademicMetadata } from '@/hooks/useAcademicMetadata'

export function AcademicMetadataRetry() {
  const { t } = useTranslation()
  const { failed, retry } = useAcademicMetadata()
  if (!failed) return null
  return (
    <button type="button" className="tm-link-button min-h-6 shrink-0" onClick={retry}>
      {t('shell.retry')}
    </button>
  )
}
