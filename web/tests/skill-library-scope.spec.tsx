// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import { SkillLibraryScope } from '@/components/space/SkillLibraryScope'
import { initI18n } from '@/i18n/init'

initI18n('en')

it('describes the shared skill library without offering a retired scope selector', () => {
  render(<SkillLibraryScope />)
  expect(screen.getByText('Skill library')).toBeVisible()
  expect(screen.queryByText(/assigned to multiple workspaces/)).not.toBeInTheDocument()
  expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
})
