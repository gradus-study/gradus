// MIT-licensed project file (not derived from DeepTutor sources).
'use client'

import { createContext, useContext, useId, useMemo, type ReactNode } from 'react'
import { presentationMode, type PresentationMode } from '@/core/answer/presentation/types'

interface PresentationContextValue {
  mode: PresentationMode
  scope: string
  turnContent: string
}

const Context = createContext<PresentationContextValue | null>(null)

export function TutorPresentationProvider({
  capability,
  answeredBy,
  turnContent,
  children,
}: {
  capability?: string
  answeredBy?: 'academic'
  turnContent: string
  children: ReactNode
}) {
  const scope = useId()
  const mode = presentationMode(capability, answeredBy)
  const value = useMemo(
    () => (mode ? { mode, scope, turnContent } : null),
    [mode, scope, turnContent]
  )
  return <Context.Provider value={value}>{children}</Context.Provider>
}

export function useTutorPresentation() {
  return useContext(Context)
}
