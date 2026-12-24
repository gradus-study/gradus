// MIT-licensed project file (not derived from DeepTutor sources).
'use client'

import { useContext } from 'react'
import { useTranslation } from 'react-i18next'
import { AppShellContext } from '@/context/AppShellContext'
import { PRESENTATION_DEMO, LEGACY_PRESENTATION_DEMO } from '@/lib/presentation/demo'
import { PresentationRenderer } from './PresentationRenderer'
import AssistantResponse from '../AssistantResponse'
import { TutorPresentationProvider } from './PresentationContext'

/** Development-only review surface; both columns contain identical synthetic content. */
export function PresentationDemo() {
  const { t } = useTranslation()
  const shell = useContext(AppShellContext)
  return (
    <main className="mx-auto h-dvh max-w-7xl overflow-y-auto p-4">
      <h1 className="mb-4 text-xl font-semibold">{t('Preview')}</h1>
      <div className="grid gap-4 lg:grid-cols-2">
        {(['light', 'dark'] as const).map(palette => (
          <section
            key={palette}
            className={`${palette === 'light' ? 'theme-snow' : 'dark'} min-w-0 rounded-lg border border-[var(--border)] bg-[var(--background)] p-6 text-[var(--foreground)]`}
          >
            <h2 className="mb-6 font-semibold">{t(palette === 'light' ? 'Light' : 'Dark')}</h2>
            <AppShellContext.Provider
              value={shell ? { ...shell, theme: palette === 'dark' ? 'dark' : 'snow' } : null}
            >
              <PresentationRenderer content={PRESENTATION_DEMO} scope={`demo-${palette}`} />
              <hr className="my-8 border-[var(--border)]" />
              <TutorPresentationProvider capability="chat" turnContent={LEGACY_PRESENTATION_DEMO}>
                <AssistantResponse content={LEGACY_PRESENTATION_DEMO} />
              </TutorPresentationProvider>
            </AppShellContext.Provider>
          </section>
        ))}
      </div>
    </main>
  )
}
