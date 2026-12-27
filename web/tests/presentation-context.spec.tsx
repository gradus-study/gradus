// MIT-licensed project file (not derived from DeepTutor sources).
import { render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import AssistantResponse from '@/components/common/AssistantResponse'
import { initI18n } from '@/i18n/init'
import {
  TutorPresentationProvider,
  useTutorPresentation,
} from '@/components/common/presentation/PresentationContext'

initI18n('en')

function Probe({ name }: { name: string }) {
  const context = useTutorPresentation()
  return (
    <output data-testid={name} data-scope={context?.scope}>
      {context ? `${context.mode}:${context.turnContent}` : 'legacy'}
    </output>
  )
}

describe('TM presentation boundary', () => {
  describe('thinking isolation', () => {
    const bodySelector = '[role="article"] > .md-renderer'
    it.each([false, true])(
      'routes thinking into a collapsed card for streaming=%s',
      async isStreaming => {
        const content = '<think>内部推理</think>\n正文'
        const { container } = render(
          <TutorPresentationProvider capability="tm_mastery" turnContent={content}>
            <AssistantResponse content={content} isStreaming={isStreaming} />
          </TutorPresentationProvider>
        )
        await waitFor(() => {
          expect(container.querySelector('details')).toHaveTextContent('内部推理')
          expect(container.querySelector(bodySelector)).toHaveTextContent('正文')
        })
        expect(container.querySelector('details')).not.toHaveAttribute('open')
        expect(container.querySelector(bodySelector)).not.toHaveTextContent('内部推理')
        expect(container.querySelector(bodySelector)).not.toHaveTextContent('<think>')
      }
    )

    it('strips generated artifact annotations from presentation messages', async () => {
      const content = '<think>内部推理</think>\n正文\n[Generated artifacts: result.png]'
      const { container } = render(
        <TutorPresentationProvider capability="tm_mastery" turnContent={content}>
          <AssistantResponse content={content} />
        </TutorPresentationProvider>
      )
      await waitFor(() => {
        expect(container.querySelector('details')).toHaveTextContent('内部推理')
        expect(container.querySelector(bodySelector)?.textContent).toBe('正文')
      })
      expect(container).not.toHaveTextContent('Generated artifacts')
    })

    it('keeps an open streamed think block out of the answer until it closes', async () => {
      const open = '<think>内部推理'
      const complete = '<think>内部推理</think>\n正文'
      const response = (content: string) => (
        <TutorPresentationProvider capability="tm_mastery" turnContent={content}>
          <AssistantResponse content={content} isStreaming />
        </TutorPresentationProvider>
      )
      const { container, rerender } = render(response(open))
      await waitFor(() => expect(container.querySelector('details')).toHaveTextContent('内部推理'))
      expect(container.querySelector('details')).toHaveAttribute('open')
      expect(container.querySelector(bodySelector)).toBeNull()
      rerender(response(complete))
      await waitFor(() => {
        expect(container.querySelector(bodySelector)).toHaveTextContent('正文')
        expect(container.querySelector('details')).not.toHaveAttribute('open')
      })
      expect(container.querySelector(bodySelector)).not.toHaveTextContent('内部推理')
    })
  })

  it.each([
    ['chat', 'legacy'],
    ['mastery_path', 'legacy'],
    ['tm_mastery', 'tm.presentation.v2:Raw [1]'],
  ])('selects the renderer for %s', (capability, expected) => {
    render(
      <TutorPresentationProvider capability={capability} turnContent="Raw [1]">
        <Probe name="answer" />
      </TutorPresentationProvider>
    )
    expect(screen.getByTestId('answer')).toHaveTextContent(expected)
  })

  it('shares a stable scope across answer segments and streamed updates', () => {
    const { rerender } = render(
      <TutorPresentationProvider capability="tm_mastery" turnContent="First">
        <Probe name="first" />
        <Probe name="second" />
      </TutorPresentationProvider>
    )
    const scope = screen.getByTestId('first').getAttribute('data-scope')
    expect(screen.getByTestId('second')).toHaveAttribute('data-scope', scope)
    rerender(
      <TutorPresentationProvider capability="tm_mastery" turnContent="First, then second">
        <Probe name="first" />
        <Probe name="second" />
      </TutorPresentationProvider>
    )
    expect(screen.getByTestId('first')).toHaveAttribute('data-scope', scope)
    expect(screen.getByTestId('second')).toHaveTextContent('First, then second')
  })
})
