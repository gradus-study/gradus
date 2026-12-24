'use client'
// Modified by the Gradus project, 2026.

import { PageContainer } from '@/components/layout/FeaturePage'
import { useEffect, useRef } from 'react'
import { browserStorage } from '@/shared/storage'
import { usePathname, useRouter } from 'next/navigation'
import { ArrowLeft } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import SettingsNav from './SettingsNav'
import { SettingsLoadStatusBanner } from './SettingsLoadStatusBanner'
import { SETTINGS_RETURN_KEY } from './SettingsReturnTracker'
import { useSettings } from '@/features/settings/store/SettingsStore'
import { useDevice } from '@/hooks/useDevice'
import { useShortcutHelpHotkey } from '@/hooks/useShortcutHelpHotkey'
import { useSettingsAccess } from '@/features/settings/navigation/SettingsAccessProvider'
import {
  isSettingsTabKey,
  resolveSettingsRoute,
} from '@/features/settings/navigation/settings-tabs'

export default function SettingsMain({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation()
  const pathname = usePathname()
  const router = useRouter()
  const { isMobile } = useDevice()
  const access = useSettingsAccess()
  const { setActiveSection } = useSettings()
  useShortcutHelpHotkey()
  const scroller = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const priorPath = useRef(pathname)
  const section = pathname.split('/')[2] || ''
  const route = resolveSettingsRoute(section || 'general', access)
  // The user tabs read best in a narrow column; the upstream admin editors
  // keep their full working width. Both start at the same left edge — the
  // container is shared, only the reading cap differs — so switching tabs
  // never moves the title.
  const narrow = isSettingsTabKey(route.tab)

  useEffect(() => {
    setActiveSection(section || 'general')
    scroller.current?.scrollTo({ top: 0, behavior: 'instant' })
    if (priorPath.current !== pathname) content.current?.focus({ preventScroll: true })
    priorPath.current = pathname
  }, [pathname, section, setActiveSection])

  const returnToApp = () => {
    let destination = '/'
    try {
      const stored = browserStorage.readRaw('session', SETTINGS_RETURN_KEY)
      if (stored?.startsWith('/') && !stored.startsWith('//') && !stored.startsWith('/settings') && !stored.startsWith('/admin'))
        destination = stored
    } catch {
      /* Home is a safe fallback. */
    }
    router.push(destination)
  }
  const returnButton = (
    <button
      type="button"
      onClick={returnToApp}
      className="flex min-h-[44px] items-center gap-2 rounded-md px-2.5 py-1.5 text-[13px] font-medium text-foreground outline-hidden transition-colors hover:bg-accent/60 hover:text-foreground focus-visible:ring-2 focus-visible:ring-[var(--ring)] md:min-h-0"
    >
      <ArrowLeft size={16} strokeWidth={1.7} />
      {t('Back to app')}
    </button>
  )

  // Mobile is two-level: /settings is the tab list, /settings/<tab> is the
  // detail with a back button to the list. Desktop/tablet always show the rail
  // beside the content; /settings renders the first tab there.
  const showList = isMobile && !section
  const showContent = !isMobile || Boolean(section)

  return (
    <div
      className="fixed inset-0 flex h-dvh overflow-hidden bg-[var(--background)]"
      data-settings-shell
    >
      {!isMobile && (
        <aside
          data-settings-rail
          className="hidden w-[68px] shrink-0 flex-col border-r border-border/60 bg-[color-mix(in_srgb,var(--muted)_25%,var(--background))] pt-3 md:flex lg:w-[248px]"
        >
          <SettingsNav />
        </aside>
      )}
      <main className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header
          data-settings-header
          className="flex h-14 shrink-0 items-center gap-2 border-b border-border/50 px-3 md:px-6"
        >
          {isMobile && section ? (
            <button
              type="button"
              onClick={() => router.push('/settings')}
              aria-label={t('Back to settings')}
              className="flex min-h-[44px] items-center gap-1.5 rounded-md px-2 text-sm font-medium text-[var(--foreground)] outline-hidden transition-colors hover:bg-accent/60 focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            >
              <ArrowLeft size={18} strokeWidth={1.7} aria-hidden />
              {t('Settings')}
            </button>
          ) : (
            <>
              {returnButton}
              {isMobile && !section ? (
                <h1 className="text-base font-semibold text-[var(--foreground)]">
                  {t('Settings')}
                </h1>
              ) : (
                <span className="text-base font-semibold text-[var(--foreground)]">
                  {t('Settings')}
                </span>
              )}
            </>
          )}
        </header>
        {showList && (
          <div
            data-settings-list
            className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden md:hidden"
          >
            <SettingsNav list />
          </div>
        )}
        {showContent && (
          <div
            ref={scroller}
            data-settings-scroll
            className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden [scrollbar-gutter:stable]"
          >
            <PageContainer
              ref={content}
              tabIndex={-1}
              className="pb-20 outline-hidden"
            >
              <SettingsLoadStatusBanner />
              {narrow ? (
                <div data-settings-column className="max-w-[860px]">
                  {children}
                </div>
              ) : (
                children
              )}
            </PageContainer>
          </div>
        )}
      </main>
    </div>
  )
}
