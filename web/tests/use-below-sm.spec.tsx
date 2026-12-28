// MIT-licensed project file (not derived from DeepTutor sources).
/** The narrow-screen switch the course chip uses to show only its icon. */
import { renderToString } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useBelowSm } from '@/features/ui-layout/tm/course/use-below-sm'

function Layout() {
  return <span>{useBelowSm() ? 'icon only' : 'with label'}</span>
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('narrow-screen switch', () => {
  it('lays out for wider screens when the server cannot know the width', () => {
    // Even if the rendering environment reports a narrow screen, a server
    // render must not guess from it: the first paint keeps the label.
    vi.spyOn(window, 'matchMedia').mockImplementation((query) => ({
      matches: true,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))

    expect(renderToString(<Layout />)).toContain('with label')
  })
})
