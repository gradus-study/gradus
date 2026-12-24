// Modified by the Gradus project, 2026.
'use client'

import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import type { CatalogModel, VoiceModelOption, VoiceOptions } from '@/lib/model-catalog-types'
import {
  DEFAULT_SPEECH_REQUEST_TIMEOUT,
  MIN_SPEECH_REQUEST_TIMEOUT,
  MAX_SPEECH_REQUEST_TIMEOUT,
} from '@/lib/voice-settings'
import { InlineTextConfirmField } from './InlineSettingField'
import { RegistryField, RegistryModelIdField } from './RegistryControls'
import { inputClass } from './shared'

export function VoiceModelFields({
  service,
  provider,
  model,
  options,
  preset,
  commitField,
  disabled,
}: {
  service: 'tts' | 'stt'
  provider: string
  model: CatalogModel
  options?: VoiceOptions
  preset?: VoiceModelOption
  commitField: (field: keyof CatalogModel, value: string) => Promise<void>
  disabled: boolean
}) {
  const { t } = useTranslation()
  const speedId = useId()
  const instructionId = useId()
  const timeoutId = useId()
  const languages = preset?.languages ?? []
  const docsUrl = preset?.docs_url ?? options?.docs_url
  return (
    <section aria-label={t('Speech options')} className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-2">
        {service === 'tts' && (
          <div className="space-y-1.5">
            <label htmlFor={timeoutId} className="text-xs font-medium">
              {t('Request timeout (seconds)')}
            </label>
            <InlineTextConfirmField
              id={timeoutId}
              type="number"
              className={inputClass}
              disabled={disabled}
              value={String(model.request_timeout ?? '')}
              min={MIN_SPEECH_REQUEST_TIMEOUT}
              max={MAX_SPEECH_REQUEST_TIMEOUT}
              step={1}
              placeholder={String(DEFAULT_SPEECH_REQUEST_TIMEOUT)}
              onCommit={v => commitField('request_timeout', v)}
            />
            <p className="text-xs text-[var(--muted-foreground)]">
              {t(
                '5–600 seconds. Leave blank for 60 seconds. Applies to voice previews and speech playback.'
              )}
            </p>
          </div>
        )}
        {service === 'tts' && (
          <>
            <RegistryModelIdField
              label={t('Response format')}
              value={model.response_format ?? ''}
              options={preset?.formats ?? []}
              disabled={disabled}
              onCommit={v => commitField('response_format', v)}
              placeholder={preset?.formats[0] ?? 'mp3'}
            />
          </>
        )}
        {(service === 'stt' || Boolean(preset?.languages.length)) && (
          <RegistryModelIdField
            label={t('Speech language')}
            value={model.language ?? ''}
            disabled={disabled}
            options={languages.map(l => l.id)}
            onCommit={v => commitField('language', v)}
            placeholder={t('Auto detect')}
          />
        )}
        {service === 'tts' && preset?.speed && (
          <div className="space-y-1.5">
            <label htmlFor={speedId} className="text-xs font-medium">
              {t('Speech speed')}
            </label>
            <InlineTextConfirmField
              id={speedId}
              type="number"
              className={inputClass}
              disabled={disabled}
              value={model.speed ?? ''}
              min={preset.speed.min}
              max={preset.speed.max}
              step={preset.speed.step}
              placeholder="1.0"
              onCommit={v => commitField('speed', v)}
            />
            <p className="text-xs text-[var(--muted-foreground)]">
              {preset.speed.min}–{preset.speed.max}×
            </p>
          </div>
        )}
        {service === 'tts' && preset?.sample_rates && (
          <RegistryModelIdField
            label={t('Sample rate (Hz)')}
            value={model.sample_rate ?? ''}
            disabled={disabled}
            options={preset.sample_rates.map(String)}
            placeholder="24000"
            onCommit={v => commitField('sample_rate', v)}
          />
        )}
        {service === 'stt' && provider === 'volcengine_speech' && (
          <RegistryField
            label={t('Speech resource ID')}
            value={model.resource_id ?? ''}
            disabled={disabled}
            placeholder="volc.bigasr.auc_turbo"
            onCommit={v => commitField('resource_id', v)}
          />
        )}
      </div>
      {service === 'tts' && preset?.instructions && (
        <div className="space-y-1.5">
          <label htmlFor={instructionId} className="text-xs font-medium">
            {t('Voice instructions')}
          </label>
          <InlineTextConfirmField
            id={instructionId}
            multiline
            rows={2}
            className={inputClass}
            disabled={disabled}
            value={model.instructions ?? ''}
            onCommit={v => commitField('instructions', v)}
            placeholder={t('For example: speak warmly and slowly.')}
          />
        </div>
      )}
      {!preset?.languages.length && service === 'tts' && (
        <p className="text-xs text-[var(--muted-foreground)]">
          {t(preset?.language_note ?? 'Language follows the text and selected voice.')}
        </p>
      )}
      {preset?.configuration_note && (
        <p className="text-xs leading-relaxed text-[var(--muted-foreground)]">
          {t(preset.configuration_note)}
        </p>
      )}
      {service === 'tts' && (
        <p className="text-xs leading-relaxed text-[var(--muted-foreground)]">
          {t(
            'Fetching the model list does not test speech synthesis. Use Preview voice to test this model and voice.'
          )}
        </p>
      )}
      {service === 'tts' && provider === 'volcengine_speech' && (
        <p className="text-xs text-[var(--muted-foreground)]">
          {t(
            'Doubao TTS uses the model resource ID to select a version. Use a voice from that version and a Speech API key, not an Ark key.'
          )}
        </p>
      )}
      <p className="text-xs leading-relaxed text-[var(--muted-foreground)]">
        {t(
          'Suggestions depend on the provider and model. You can enter other model, voice and language IDs supported by your account.'
        )}
        {docsUrl && (
          <>
            {' '}
            <a
              href={docsUrl}
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-4"
            >
              {t('Provider voice documentation')}
            </a>
          </>
        )}
      </p>
    </section>
  )
}
