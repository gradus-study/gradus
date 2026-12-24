// MIT-licensed project file (not derived from DeepTutor sources).
'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useEffect, useId, useState } from 'react'
import {
  Archive,
  ChevronLeft,
  ChevronRight,
  LayoutGrid,
  LogOut,
  Settings,
  ShieldCheck,
  UserRound,
} from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { UserAvatar } from '@/components/UserAvatar'
import { useAuthStatus } from '@/hooks/useAuthStatus'
import { AUTH_PROFILE_CHANGED_EVENT, fetchAuthStatus, logout, type AuthStatus } from '@/lib/auth'
import { displayNameOf } from '@/lib/display-name'
import { useMenuPopover } from '@/shared/ui/useMenuPopover'
import { MORE_ENTRIES } from './shell-entries'

/**
 * The sidebar's foot: who is signed in, and the account's places. Settings,
 * the archive and the profile are here rather than in the sidebar because
 * they are visited now and then, not every session. "More" holds the upstream
 * tools kept for now (calendar, task board, co-writer).
 */
export function AccountMenu({ onNavigate }: { onNavigate?: () => void }) {
  const { t } = useTranslation()
  const router = useRouter()
  const { enabled, isAdmin } = useAuthStatus()
  const [status, setStatus] = useState<AuthStatus | null>(null)
  const [open, setOpen] = useState(false)
  const [more, setMore] = useState(false)
  const rootRef = useMenuPopover<HTMLDivElement>(open, setOpen)
  const menuId = useId()

  useEffect(() => {
    let alive = true
    const load = () => {
      void fetchAuthStatus().then(next => {
        if (alive && next?.authenticated) setStatus(next)
      })
    }
    load()
    // A display-name save patches the cached status and fires this event;
    // re-reading answers with the fresh name without a reload.
    window.addEventListener(AUTH_PROFILE_CHANGED_EVENT, load)
    return () => {
      alive = false
      window.removeEventListener(AUTH_PROFILE_CHANGED_EVENT, load)
    }
  }, [])

  // The submenu swaps in place; focus follows it so arrow keys keep working.
  useEffect(() => {
    if (open)
      rootRef.current?.querySelector<HTMLElement>('[role="menu"] [role="menuitem"]')?.focus()
  }, [more, open, rootRef])

  const moreEntries = MORE_ENTRIES
  const name = (status && displayNameOf(status)) || t('shell.account')

  const close = () => {
    setOpen(false)
    onNavigate?.()
  }

  const signOut = async () => {
    setOpen(false)
    const result = await logout()
    if (result.continuationUrl) {
      window.location.assign(result.continuationUrl)
      return
    }
    router.replace(result.ssoCookieMayRemain ? '/login?sso=may_remain' : '/login')
  }

  return (
    <div ref={rootRef} className="tm-account">
      <div className="tm-account-row">
        <button
          type="button"
          className="tm-account-trigger"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          aria-label={t('shell.accountMenu', { name })}
          onClick={() => {
            // Each opening starts at the account's own items.
            setMore(false)
            setOpen(value => !value)
          }}
        >
          {status?.username ? (
            <UserAvatar
              username={status.username}
              displayName={status.display_name}
              userId={status.user_id}
              avatar={status.avatar}
              size={26}
              suppressTitle
            />
          ) : (
            <span className="tm-account-glyph" aria-hidden>
              <UserRound size={15} strokeWidth={1.8} />
            </span>
          )}
          <span className="tm-account-name">{name}</span>
        </button>
      </div>
      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label={more ? t('shell.more') : t('shell.account')}
          className="dt-popover tm-account-menu"
        >
          {more ? (
            <>
              <button
                type="button"
                role="menuitem"
                className="dt-menu-item is-quiet"
                onClick={() => setMore(false)}
              >
                <ChevronLeft size={16} strokeWidth={1.7} aria-hidden />
                <span>{t('shell.back')}</span>
              </button>
              <div className="dt-menu-divider" />
              {moreEntries.map(entry => (
                <Link
                  key={entry.href}
                  role="menuitem"
                  href={entry.href}
                  prefetch={false}
                  onClick={close}
                  className="dt-menu-item"
                >
                  <entry.icon size={16} strokeWidth={1.6} aria-hidden />
                  <span>{t(entry.label)}</span>
                </Link>
              ))}
            </>
          ) : (
            <>
              {status?.username && (
                <div className="dt-menu-label tm-menu-account">{displayNameOf(status)}</div>
              )}
              {enabled && status?.username && (
                <Link
                  role="menuitem"
                  href="/profile"
                  prefetch={false}
                  onClick={close}
                  className="dt-menu-item"
                >
                  <UserRound size={16} strokeWidth={1.6} aria-hidden />
                  <span>{t('shell.profile')}</span>
                </Link>
              )}
              <Link
                role="menuitem"
                href="/settings"
                prefetch={false}
                onClick={close}
                className="dt-menu-item"
              >
                <Settings size={16} strokeWidth={1.6} aria-hidden />
                <span>{t('shell.settings')}</span>
              </Link>
              <Link
                role="menuitem"
                href="/settings/archive"
                prefetch={false}
                onClick={close}
                className="dt-menu-item"
              >
                <Archive size={16} strokeWidth={1.6} aria-hidden />
                <span>{t('shell.archived')}</span>
              </Link>
              {enabled && isAdmin && (
                <Link
                  role="menuitem"
                  href="/admin"
                  prefetch={false}
                  onClick={close}
                  className="dt-menu-item"
                >
                  <ShieldCheck size={16} strokeWidth={1.6} aria-hidden />
                  <span>{t('shell.adminPanel')}</span>
                </Link>
              )}
              {moreEntries.length > 0 && (
                <button
                  type="button"
                  role="menuitem"
                  aria-haspopup="menu"
                  className="dt-menu-item"
                  onClick={() => setMore(true)}
                >
                  <LayoutGrid size={16} strokeWidth={1.6} aria-hidden />
                  <span className="flex-1">{t('shell.more')}</span>
                  <ChevronRight size={16} strokeWidth={1.7} aria-hidden />
                </button>
              )}
              {enabled && status?.username && (
                <>
                  <div className="dt-menu-divider" />
                  <button
                    type="button"
                    role="menuitem"
                    className="dt-menu-item"
                    onClick={() => void signOut()}
                  >
                    <LogOut size={16} strokeWidth={1.6} aria-hidden />
                    <span>{t('shell.signOut')}</span>
                  </button>
                </>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}
