// Modified by the Gradus project, 2026.
import assert from 'node:assert/strict'
import test from 'node:test'

import { html5PlayerController } from '../lib/video-player-controller'

test('maps playback rate onto an HTML5 media element', () => {
  let paused = 0
  const media = {
    currentTime: 5,
    duration: 80,
    playbackRate: 1,
    play: async () => undefined,
    pause: () => {
      paused += 1
    },
  } as unknown as HTMLMediaElement
  const controller = html5PlayerController(media)

  controller.setPlaybackRate(1.75)
  assert.equal(controller.playbackRate(), 1.75)
  assert.equal(media.playbackRate, 1.75)

  controller.setPlaybackRate(Number.NaN)
  assert.equal(controller.playbackRate(), 1)
  controller.destroy()
  assert.equal(paused, 1)
})
