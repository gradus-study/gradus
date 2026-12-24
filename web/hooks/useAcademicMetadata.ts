'use client'
// MIT-licensed project file (not derived from DeepTutor sources).

import { useEffect, useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import {
  fetchAcademicMetadata,
  getAcademicMetadataSnapshot,
  getAcademicMetadataServerSnapshot,
  subscribeAcademicMetadata,
} from '@/lib/academic-api'

const retry = () => {
  void fetchAcademicMetadata().catch(() => {})
}

export function useAcademicMetadata() {
  const state = useSyncExternalStore(
    subscribeAcademicMetadata,
    getAcademicMetadataSnapshot,
    getAcademicMetadataServerSnapshot
  )
  useEffect(() => {
    if (!getAcademicMetadataSnapshot().data && !getAcademicMetadataSnapshot().failed) retry()
  }, [])
  return { ...state, retry }
}

export function useDisciplineLabel(): (discipline: string) => string {
  const { t } = useTranslation()
  const { data } = useAcademicMetadata()
  return discipline => {
    const label = data?.subjects.find(subject => subject.value === discipline)?.label
    return label ? t(label) : discipline
  }
}
