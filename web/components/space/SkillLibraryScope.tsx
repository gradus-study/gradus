// Modified by the Gradus project, 2026.
import { useTranslation } from 'react-i18next'

export function SkillLibraryScope() {
  const { t } = useTranslation()
  return (
    <div className="mb-5 space-y-2">
      <p className="text-sm">{t('Skill library')}</p>
      <p className="text-xs text-[var(--muted-foreground)]">
        {t('Shared skills can be assigned to multiple workspaces.')}
      </p>
    </div>
  )
}
