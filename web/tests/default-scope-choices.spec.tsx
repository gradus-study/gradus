// MIT-licensed project file (not derived from DeepTutor sources).
import { act, render, renderHook, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { SkillLibraryScope } from '@/components/space/SkillLibraryScope'
import { useWorkspaceChoices } from '@/components/workspaces/useWorkspaceChoices'
import { initI18n } from '@/i18n/init'

initI18n('en')

it('describes the shared skill library without offering a retired scope selector', () => {
  render(<SkillLibraryScope />)
  expect(screen.getByText('Skill library')).toBeVisible()
  expect(screen.queryByText(/assigned to multiple workspaces/)).not.toBeInTheDocument()
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
})

it('keeps the sole default choice and URL unchanged when a caller chooses a retired workspace', () => {
  window.history.replaceState({}, '', '/space/skills')
  const { result, rerender } = renderHook(useWorkspaceChoices)
  expect(result.current.choices).toEqual([{ workspace_id: '', display_name: 'General workspace' }])
  act(() => result.current.choose('retired-workspace'))
  rerender()
  expect(result.current.active).toBe('')
  expect(result.current.currentName).toBe('General workspace')
  expect(result.current.choices).toEqual([{ workspace_id: '', display_name: 'General workspace' }])
  expect(window.location.pathname + window.location.search).toBe('/space/skills')
})
