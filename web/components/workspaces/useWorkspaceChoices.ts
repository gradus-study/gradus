// Modified by the Gradus project, 2026.
import { useTranslation } from 'react-i18next'

/** The sole account scope after the selectable workspace feature was retired. */
export function useWorkspaceChoices() {
  const { t } = useTranslation()
  const currentName = t('General workspace')
  return {
    active: '',
    currentName,
    choices: [{ workspace_id: '', display_name: currentName }],
    choose: (_workspaceId: string) => undefined,
  }
}
