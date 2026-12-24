// MIT-licensed project file (not derived from DeepTutor sources).

import { act, render } from '@testing-library/react'
import { useLayoutEffect, useRef } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useReadingAnchor, type ReadingAnchor } from './useReadingAnchor'

const VIEW = 800

interface Slot {
  id: string
  height: number
  /** Heights of its blocks; none while the page waits for its text. */
  blocks?: number[]
}

/** jsdom has no layout: stack the slots and their blocks as the column does. */
function layout(root: HTMLElement) {
  const box = (top: number, height: number) =>
    ({ top, height, bottom: top + height, left: 0, right: 0, width: 600 }) as DOMRect
  let top = 0
  for (const slot of root.querySelectorAll<HTMLElement>('[data-reader-page-id]')) {
    const start = top
    const height = Number(slot.dataset.height)
    slot.getBoundingClientRect = () => box(start - root.scrollTop, height)
    Object.defineProperty(slot, 'offsetHeight', { configurable: true, value: height })
    let inner = start
    for (const block of slot.querySelectorAll<HTMLElement>('[data-reader-block-id]')) {
      const from = inner
      const size = Number(block.dataset.height)
      block.getBoundingClientRect = () => box(from - root.scrollTop, size)
      inner += size
    }
    top += height
  }
  root.getBoundingClientRect = () => box(0, VIEW)
  Object.defineProperty(root, 'scrollHeight', { configurable: true, value: top })
  Object.defineProperty(root, 'clientHeight', { configurable: true, value: VIEW })
}

let anchor: ReadingAnchor
let root: HTMLElement
let resized: () => void = () => {}

function Column({ slots, enabled = true }: { slots: Slot[]; enabled?: boolean }) {
  const rootRef = useRef<HTMLDivElement>(null)
  const current = useReadingAnchor({ rootRef, enabled, revision: slots })
  useLayoutEffect(() => {
    anchor = current
  })
  return (
    <div
      ref={element => {
        rootRef.current = element
        if (!element) return
        root = element
        layout(element)
      }}
    >
      <div>
        {slots.map(slot => (
          <div
            key={slot.id}
            data-reader-page-id={slot.id}
            data-height={slot.height}
            data-reader-awaiting={slot.blocks ? undefined : ''}
            className={slot.blocks ? 'tm-reader-page-slot-reflow' : undefined}
          >
            {slot.blocks?.map((height, index) => (
              <p key={index} data-reader-block-id={`${slot.id}-${index}`} data-height={height} />
            ))}
          </div>
        ))}
      </div>
    </div>
  )
}

const waiting = (id: string, height = 1000): Slot => ({ id, height })
const text = (id: string, ...blocks: number[]): Slot => ({
  id,
  height: blocks.reduce((sum, height) => sum + height, 0),
  blocks,
})
const topOf = (id: string) =>
  root.querySelector(`[data-reader-page-id="${id}"]`)!.getBoundingClientRect().top
const scrollTo = (top: number) => {
  root.scrollTop = top
  act(() => void root.dispatchEvent(new Event('scroll')))
}

describe('useReadingAnchor', () => {
  beforeEach(() => {
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: () => void) {
          resized = callback
        }
        observe() {}
        disconnect() {}
      }
    )
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('keeps a jump on its page while the pages before it arrive', () => {
    const { rerender } = render(<Column slots={[waiting('1'), waiting('2'), waiting('3')]} />)
    root.scrollTop = 2000
    anchor.hold('3')
    expect(anchor.holding()).toBe(true)

    rerender(<Column slots={[waiting('1'), text('2', 900, 900), waiting('3')]} />)
    expect(topOf('3')).toBe(0)
    rerender(<Column slots={[text('1', 300), text('2', 900, 900), text('3', 900)]} />)
    expect(topOf('3')).toBe(0)
  })

  it.each(['wheel', 'touchmove', 'pointerdown'])('stops holding on %s', input => {
    const { rerender } = render(<Column slots={[waiting('1'), text('2', 400, 1600)]} />)
    root.scrollTop = 1000
    anchor.hold('2')
    root.dispatchEvent(new Event(input))
    expect(anchor.holding()).toBe(false)
    scrollTo(1500)
    // The page grows above the place the learner moved to; that place stays.
    rerender(<Column slots={[text('1', 1300), text('2', 400, 1600)]} />)
    expect(root.scrollTop).toBe(1800)
    expect(topOf('2')).toBe(-500)
  })

  it('stops holding when the page is scrolled away without any input event', () => {
    render(<Column slots={[waiting('1'), waiting('2'), waiting('3')]} />)
    root.scrollTop = 1000
    anchor.hold('2')
    act(() => void root.dispatchEvent(new Event('scroll')))
    expect(anchor.holding()).toBe(true)
    scrollTo(1400)
    expect(anchor.holding()).toBe(false)
    expect(root.scrollTop).toBe(1400)
  })

  it.each([
    ['taller', [text('1', 2500), waiting('2'), waiting('3'), waiting('4')]],
    ['shorter', [text('1', 300), waiting('2'), waiting('3'), waiting('4')]],
  ])('lets go when text arrives %s in the frame of a scroll without input', (_, next) => {
    // Find-in-page: the scroll event has not been delivered when the page renders.
    const { rerender } = render(
      <Column slots={[waiting('1'), waiting('2'), waiting('3'), waiting('4')]} />
    )
    root.scrollTop = 1000
    anchor.hold('2')
    root.scrollTop = 2300
    rerender(<Column slots={next} />)
    expect(anchor.holding()).toBe(false)
    expect(root.scrollTop).toBe(2300)
  })

  it('lets go when a scroll without input ends at the bottom', () => {
    render(<Column slots={[waiting('1'), waiting('2'), waiting('3'), waiting('4')]} />)
    root.scrollTop = 1000
    anchor.hold('2')
    scrollTo(3200)
    expect(anchor.holding()).toBe(false)
  })

  it('keeps a jump near the end when shorter text pulls the position back', () => {
    const { rerender } = render(<Column slots={[waiting('1'), waiting('2'), waiting('3')]} />)
    root.scrollTop = 2000
    anchor.hold('3')
    // The browser clamps to the new end before the page can settle.
    root.scrollTop = 1500
    rerender(<Column slots={[waiting('1'), text('2', 300), waiting('3')]} />)
    expect(anchor.holding()).toBe(true)
    expect(topOf('3')).toBe(0)
  })

  it('keeps the line being read when its own page changes above it', () => {
    render(<Column slots={[text('1', 600, 600, 600), waiting('2')]} />)
    scrollTo(700)
    const line = root.querySelector<HTMLElement>('[data-reader-block-id="1-1"]')!
    expect(line.getBoundingClientRect().top).toBe(-100)
    // A formula above the line is typeset: no render, only a new height.
    root.querySelector<HTMLElement>('[data-reader-block-id="1-0"]')!.dataset.height = '750'
    root.querySelector<HTMLElement>('[data-reader-page-id="1"]')!.dataset.height = '1950'
    layout(root)
    resized()
    expect(line.getBoundingClientRect().top).toBe(-100)
  })

  it('stays equally far into a page that is replaced as a whole', () => {
    const { rerender } = render(<Column slots={[waiting('1'), waiting('2', 2000)]} />)
    scrollTo(1500)
    rerender(<Column slots={[waiting('1'), text('2', 1000)]} />)
    expect(topOf('2')).toBe(-250)
  })

  it('writes nothing when the browser already kept the place', () => {
    const { rerender } = render(<Column slots={[waiting('1'), text('2', 2000)]} />)
    scrollTo(1200)
    const write = vi.fn()
    let top = 1500
    Object.defineProperty(root, 'scrollTop', { configurable: true, get: () => top, set: write })
    rerender(<Column slots={[waiting('1', 1300), text('2', 2000)]} />)
    expect(write).not.toHaveBeenCalled()
    top = 0
  })

  it('gives waiting pages the usual height of the text pages, once scrolling rests', () => {
    vi.useFakeTimers()
    render(<Column slots={[text('1', 500), text('2', 520), text('3', 2400), waiting('4')]} />)
    const estimate = () => root.style.getPropertyValue('--tm-reader-reflow-estimate')
    scrollTo(100)
    resized()
    vi.advanceTimersByTime(100)
    expect(estimate()).toBe('')
    vi.advanceTimersByTime(200)
    expect(estimate()).toBe('520px')
  })

  it('leaves other views alone', () => {
    const { rerender } = render(<Column enabled={false} slots={[waiting('1'), waiting('2')]} />)
    root.scrollTop = 1000
    anchor.hold('2')
    expect(anchor.holding()).toBe(false)
    rerender(<Column enabled={false} slots={[text('1', 400), waiting('2')]} />)
    expect(root.scrollTop).toBe(1000)
    // The jump belonged to that view; opening the text column must not return to it.
    rerender(<Column slots={[text('1', 400), waiting('2')]} />)
    expect(anchor.holding()).toBe(false)
  })
})
