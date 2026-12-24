// MIT-licensed project file (not derived from DeepTutor sources).

import { act, render } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { useScrollPageTracker } from './useScrollPageTracker'

const PAGE_IDS = ['1', '2']

function Column({ onChange }: { onChange: (pageId: string) => void }) {
  const rootRef = useRef<HTMLDivElement>(null)
  useScrollPageTracker({ rootRef, pageIds: PAGE_IDS, enabled: true, onActivePageChange: onChange })
  return (
    <div ref={rootRef}>
      {PAGE_IDS.map(id => <div key={id} data-reader-page-id={id} />)}
    </div>
  )
}

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it('keeps page one current when it shrinks and page two comes into view', () => {
  let observed: (entries: Array<Partial<IntersectionObserverEntry>>) => void = () => {}
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(callback: typeof observed) {
        observed = callback
      }
      observe() {}
      disconnect() {}
    },
  )
  // Nothing is scrolled: page one starts below the column's 60 px top padding.
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const id = (this as HTMLElement).dataset.readerPageId
    const top = id === '1' ? 60 : id === '2' ? 400 : 0
    return new DOMRect(0, top, 700, 300)
  })
  const onChange = vi.fn()
  const { container } = render(<Column onChange={onChange} />)

  const second = container.querySelector('[data-reader-page-id="2"]')!
  act(() => observed([{ target: second, isIntersecting: true }]))
  expect(onChange.mock.calls).toEqual([['1']])
})
