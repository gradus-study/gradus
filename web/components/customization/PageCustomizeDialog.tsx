// Modified by the Gradus project, 2026.
'use client'

import { useState } from 'react'
import { Loader2, RotateCcw } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { Dialog } from '@/shared/ui/Dialog'
import { usePageCustomization } from '@/context/PageCustomizationContext'
import {
  DEFAULT_PAGE_CUSTOMIZATION,
  toggleHidden,
  type PageCustomization,
  type ComposerControls,
} from '@/lib/page-customization'
import type { CapabilityDef } from '@/features/capabilities/presentation'
import { useCapabilityLabel } from '@/features/ui-layout/tokens'
import { LEARNING_SURFACES } from '@/components/learning/surfaces'

const actionClass =
  'inline-flex items-center justify-center gap-2 rounded-lg px-3 py-2 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring disabled:opacity-50'

export function ChoiceRow({
  label,
  description,
  checked,
  onChange,
}: {
  label: string
  description?: string
  checked: boolean
  onChange: () => void
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={onChange}
      className="flex w-full cursor-pointer items-center gap-4 rounded-xl border border-border p-3.5 text-left transition-colors hover:bg-muted/40 focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
    >
      <span className="min-w-0 flex-1">
        <span className="block text-sm font-medium">{label}</span>
        {description && (
          <span className="mt-1 block text-xs leading-relaxed text-muted-foreground">
            {description}
          </span>
        )}
      </span>
      <span
        aria-hidden
        className={`flex h-5 w-9 shrink-0 items-center rounded-full p-0.5 transition-colors ${checked ? 'bg-primary' : 'bg-muted-foreground/25'}`}
      >
        <span
          className={`h-4 w-4 rounded-full bg-background shadow-sm transition-transform motion-reduce:transition-none ${checked ? 'translate-x-4' : ''}`}
        />
      </span>
    </button>
  )
}

export default function PageCustomizeDialog({
  page,
  initial,
  capabilities,
  learningKinds,
  onClose,
}: {
  page: 'chat' | 'learning'
  initial: PageCustomization
  capabilities: CapabilityDef[]
  learningKinds?: string[]
  onClose: () => void
}) {
  const { t } = useTranslation()
  const capabilityLabel = useCapabilityLabel()
  const { save, loading, error: loadError, reload } = usePageCustomization()
  const [draft, setDraft] = useState(() => structuredClone(initial))
  const [tab, setTab] = useState<'modes' | 'controls'>('modes')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState(false)
  async function commit() {
    setSaving(true)
    setError(false)
    try {
      await save(page, draft[page])
      onClose()
    } catch {
      setError(true)
      setSaving(false)
    }
  }
  return (
    <Dialog
      open
      title={t('customize.title')}
      description={t('customize.description')}
      onClose={onClose}
      closeLabel={t('Close')}
      size="lg"
      busy={saving}
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-3">
          <button
            type="button"
            disabled={saving}
            className={`${actionClass} text-muted-foreground hover:bg-muted`}
            onClick={() =>
              setDraft(previous => ({
                ...previous,
                [page]: structuredClone(DEFAULT_PAGE_CUSTOMIZATION[page]),
              }))
            }
          >
            <RotateCcw size={14} />
            {t('customize.reset')}
          </button>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={saving}
              className={`${actionClass} hover:bg-muted`}
              onClick={onClose}
            >
              {t('Cancel')}
            </button>
            <button
              type="button"
              disabled={saving || loading || loadError}
              onClick={() => void commit()}
              className={`${actionClass} bg-primary text-primary-foreground hover:bg-[var(--primary-hover)]`}
            >
              {saving && <Loader2 size={14} className="animate-spin" />}
              {t(saving ? 'Saving...' : 'Save')}
            </button>
          </div>
        </div>
      }
    >
      {(error || loadError) && (
        <div
          role="alert"
          className="mb-4 rounded-lg bg-destructive/10 p-3 text-sm text-destructive"
        >
          {t('customize.saveError')}
          {loadError && (
            <button type="button" className="ml-2 underline" onClick={reload}>
              {t('Retry')}
            </button>
          )}
        </div>
      )}
      {loading ? (
        <div role="status" className="flex justify-center p-12">
          <Loader2 className="animate-spin text-muted-foreground" />
        </div>
      ) : (
        <>
          {page === 'chat' ? (
            <>
              <div
                className="mb-5 flex gap-1 rounded-xl bg-muted/60 p-1"
                role="group"
                aria-label={t('customize.sections')}
              >
                {(['modes', 'controls'] as const).map(item => (
                  <button
                    key={item}
                    type="button"
                    aria-pressed={tab === item}
                    onClick={() => setTab(item)}
                    className={`flex-1 rounded-lg px-3 py-2 text-sm transition-colors ${tab === item ? 'bg-background text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground'}`}
                  >
                    {t(`customize.${item}`)}
                  </button>
                ))}
              </div>
              {tab === 'modes' && (
                <div className="space-y-2">
                  <p className="mb-3 text-xs leading-relaxed text-muted-foreground">
                    {t('customize.modesHint')}
                  </p>
                  {capabilities
                    .filter(cap => cap.value && !cap.legacy)
                    .map(cap => (
                      <ChoiceRow
                        key={cap.value}
                        label={capabilityLabel(cap)}
                        description={t(cap.description)}
                        checked={!draft.chat.hidden_modes.includes(cap.value)}
                        onChange={() =>
                          setDraft(previous => ({
                            ...previous,
                            chat: {
                              ...previous.chat,
                              hidden_modes: toggleHidden(previous.chat.hidden_modes, cap.value),
                            },
                          }))
                        }
                      />
                    ))}
                </div>
              )}
              {tab === 'controls' && (
                <div className="space-y-2">
                  {(
                    [
                      'skills',
                      'mcp',
                      'preferences',
                      'voice',
                    ] as (keyof ComposerControls)[]
                  ).map(key => (
                    <ChoiceRow
                      key={key}
                      label={t(`customize.control.${key}`)}
                      checked={draft.chat.controls[key] ?? true}
                      onChange={() =>
                        setDraft(previous => ({
                          ...previous,
                          chat: {
                            ...previous.chat,
                            controls: {
                              ...previous.chat.controls,
                              [key]: !previous.chat.controls[key],
                            },
                          },
                        }))
                      }
                    />
                  ))}
                </div>
              )}
            </>
          ) : (
            <div className="space-y-2">
              <p className="mb-3 text-xs leading-relaxed text-muted-foreground">
                {t('customize.learningHint')}
              </p>
              {LEARNING_SURFACES.filter(
                surface => !learningKinds || learningKinds.includes(surface.kind)
              ).map(surface => (
                <ChoiceRow
                  key={surface.kind}
                  label={t(surface.title)}
                  description={t(surface.description)}
                  checked={!draft.learning.hidden_features.includes(surface.kind)}
                  onChange={() =>
                    setDraft(previous => ({
                      ...previous,
                      learning: {
                        hidden_features: toggleHidden(
                          previous.learning.hidden_features,
                          surface.kind
                        ),
                      },
                    }))
                  }
                />
              ))}
            </div>
          )}
        </>
      )}
    </Dialog>
  )
}
