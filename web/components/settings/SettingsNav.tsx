'use client'
// Modified by the Gradus project, 2026.

import { useRef } from 'react'
import { usePathname, useRouter } from 'next/navigation'
import {
  Archive,
  Database,
  Info,
  Palette,
  Plug,
  Settings2,
  type LucideIcon,
} from 'lucide-react'
import { useTranslation } from 'react-i18next'
import Tooltip from '@/shared/ui/Tooltip'
import { useDevice } from '@/hooks/useDevice'
import { useSettingsAccess } from '@/features/settings/navigation/SettingsAccessProvider'
import {
  SETTINGS_PANEL_ID,
  SHARED_SETTINGS_TABS,
  resolveSettingsRoute,
  settingsTabId,
  type SettingsTabKey,
} from '@/features/settings/navigation/settings-tabs'
import { useLibraryStorage } from '@/features/settings/sections/library-availability'

const TAB_META: Record<SettingsTabKey, { label: string; icon: LucideIcon }> = {
  general: { label: 'Settings tab general', icon: Settings2 },
  appearance: { label: 'Appearance', icon: Palette },
  kb: { label: 'Settings tab library', icon: Database },
  archive: { label: 'Settings tab archive', icon: Archive },
  ext: { label: 'Settings tab extensions', icon: Plug },
  about: { label: 'Settings tab about', icon: Info },
}

interface RailEntry {
  key: string
  label: string
  icon: LucideIcon
  href: string
}

export default function SettingsNav({
  onNavigate,
  list = false,
}: {
  onNavigate?: () => void;
  /** Mobile first-level list: full-width rows with >=44px touch targets. */
  list?: boolean;
}) {
  const { t } = useTranslation()
  const pathname = usePathname()
  const router = useRouter()
  const access = useSettingsAccess()
  const { isDesktop } = useDevice()
  const library = useLibraryStorage(access)
  const refs = useRef<Record<string, HTMLAnchorElement | null>>({})
  const section = pathname.split('/')[2] || 'general'
  const active = resolveSettingsRoute(section, access).tab

  // The same seven tabs for every role; the Library tab hides when the role
  // has no rows. About always closes the rail.
  const entries: RailEntry[] = SHARED_SETTINGS_TABS.filter(
    key => key !== 'kb' || library.available,
  )
    .map((key): RailEntry => ({
      key,
      label: t(TAB_META[key].label),
      icon: TAB_META[key].icon,
      href: `/settings/${key}`,
    }))
    .concat({
      key: 'about',
      label: t(TAB_META.about.label),
      icon: TAB_META.about.icon,
      href: '/settings/about',
    })

  const select = (entry: RailEntry) => {
    onNavigate?.()
    router.push(entry.href)
  }

  const onKeyDown = (event: React.KeyboardEvent<HTMLAnchorElement>) => {
    const index = entries.findIndex(entry => entry.key === active)
    let next: number | null = null
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
      next = (index + 1) % entries.length
    } else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') {
      next = (index - 1 + entries.length) % entries.length
    } else if (event.key === 'Home') {
      next = 0
    } else if (event.key === 'End') {
      next = entries.length - 1
    }
    if (next === null) return
    event.preventDefault()
    const entry = entries[next]
    refs.current[entry.key]?.focus()
    select(entry)
  }

  const renderEntry = (entry: RailEntry) => {
    const Icon = entry.icon
    const selected = entry.key === active
    const link = (
      <a
        key={entry.key}
        ref={node => {
          refs.current[entry.key] = node
        }}
        href={entry.href}
        role="tab"
        id={settingsTabId(entry.key)}
        aria-selected={selected}
        aria-controls={list ? undefined : SETTINGS_PANEL_ID}
        aria-label={entry.label}
        tabIndex={selected ? 0 : -1}
        data-tour={`tour-nav-${entry.key}`}
        onClick={event => {
          event.preventDefault()
          select(entry)
        }}
        onKeyDown={onKeyDown}
        className={`flex shrink-0 items-center gap-2.5 rounded-lg text-sm outline-hidden transition-colors focus-visible:ring-2 focus-visible:ring-[var(--ring)] ${
          list ? 'min-h-[44px] px-3' : 'h-10 w-full justify-center px-2.5 lg:justify-start'
        } ${
          selected
            ? 'bg-[var(--accent)] font-medium text-[var(--foreground)]'
            : 'text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]'
        }`}
      >
        <Icon size={16} strokeWidth={1.7} aria-hidden className="shrink-0" />
        <span className={`min-w-0 flex-1 truncate ${list ? '' : 'hidden lg:block'}`}>
          {entry.label}
        </span>
      </a>
    )
    // The tablet rail collapses labels to icons, so the hint moves into the
    // shared Tooltip (aria-label stays the accessible name).
    if (list || isDesktop) return link
    return (
      <Tooltip key={entry.key} label={entry.label} side="right" className="w-full">
        {link}
      </Tooltip>
    )
  }

  return (
    <nav
      role="tablist"
      aria-label={t('Settings sections')}
      aria-orientation="vertical"
      className={
        list
          ? 'flex flex-col gap-1 px-3 pb-6 pt-2'
          : 'flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto px-2.5 pb-6 pt-1'
      }
      data-settings-tabs
    >
      {entries.map(renderEntry)}
    </nav>
  )
}
