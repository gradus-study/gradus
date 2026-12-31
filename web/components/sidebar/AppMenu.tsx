'use client'
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/components/sidebar/WorkspaceMenu.tsx.

import Image from 'next/image'
import Link from 'next/link'
import { useId, useState, type ReactNode } from 'react'
import { ChevronDown, Settings } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { useMenuPopover } from '@/shared/ui/useMenuPopover'
import Tooltip from '@/shared/ui/Tooltip'
import { clientLabel } from '@/lib/version'
import { PRODUCT_NAME } from '@/components/layout/Wordmark'

/**
 * The sidebar's header and account-level places that used to sit in the footer.
 */
export function AppMenu({
  accountSlot,
  onNavigate,
  compact = false,
}: {
  accountSlot?: ReactNode
  onNavigate?: () => void
  /** The collapsed rail's form: the brand mark alone, opening beside the rail. */
  compact?: boolean
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const rootRef = useMenuPopover<HTMLDivElement>(open, setOpen)
  const menuId = useId()
  const close = () => {
    setOpen(false)
    onNavigate?.()
  }
  return (
    <div ref={rootRef} className={`dt-app-menu ${compact ? 'is-rail' : ''}`}>
      {compact ? (
        <Tooltip label={PRODUCT_NAME} description={t('Settings')} side="right" suppressed={open}>
          <button
            type="button"
            aria-haspopup="menu"
            aria-expanded={open}
            aria-controls={menuId}
            aria-label={PRODUCT_NAME}
            onClick={() => setOpen(value => !value)}
            className="dt-app-trigger"
          >
            <Image src="/brand/icon.svg" alt="" width={22} height={22} className="shrink-0" />
          </button>
        </Tooltip>
      ) : (
        <button
          type="button"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={menuId}
          onClick={() => setOpen(value => !value)}
          className="dt-app-trigger"
        >
          <Image src="/brand/icon.svg" alt="" width={22} height={22} className="shrink-0" />
          <span className="min-w-0 flex-1 truncate text-left">{PRODUCT_NAME}</span>
          <ChevronDown size={14} strokeWidth={1.8} className="shrink-0 opacity-60" />
        </button>
      )}
      {open && (
        <div id={menuId} role="menu" aria-label={PRODUCT_NAME} className="dt-popover dt-app-panel">
          <Link role="menuitem" href="/settings" prefetch={false} onClick={close} className="dt-menu-item">
            <Settings size={16} strokeWidth={1.6} />
            <span className="flex-1">{t('Settings')}</span>
          </Link>
          {accountSlot ? <div className="dt-menu-slot">{accountSlot}</div> : null}
          <div className="dt-menu-divider" />
          <div className="dt-menu-footer">
            <span
              className="min-w-0 truncate"
              title={clientLabel(process.env.NEXT_PUBLIC_APP_VERSION)}
            >
              {clientLabel(process.env.NEXT_PUBLIC_APP_VERSION, 'short')}
            </span>
          </div>
        </div>
      )}
    </div>
  )
}
