// MIT-licensed project file (not derived from DeepTutor sources).
import { render } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import AssistantResponse from '@/components/common/AssistantResponse'
import { TutorPresentationProvider } from '@/components/common/presentation/PresentationContext'
import { initI18n } from '@/i18n/init'

initI18n('en')

const fixture = vi.hoisted(() => ({
  renderer: vi.fn((_props: Record<string, unknown>) => null),
}))

vi.mock('next/dynamic', () => ({
  default: () => fixture.renderer,
}))

it('passes scope and full turn content to the renderer without the context mode', () => {
  const content = '<think>Reasoning</think>\n:cite[1]'
  render(
    <TutorPresentationProvider capability="tm_mastery" turnContent={content}>
      <AssistantResponse content={content} />
    </TutorPresentationProvider>
  )
  expect(fixture.renderer).toHaveBeenCalled()
  const props = fixture.renderer.mock.calls.at(-1)![0]
  expect(props).toMatchObject({
    scope: expect.any(String),
    turnContent: content,
    content: '\n:cite[1]',
  })
  expect(props).not.toHaveProperty('mode')
})
