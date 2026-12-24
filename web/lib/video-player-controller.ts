// Modified by the Gradus project, 2026.
export interface PlayerController {
  currentTime(): number
  duration(): number
  playbackRate(): number
  seek(seconds: number): void
  setPlaybackRate(rate: number): void
  play(): void
  pause(): void
  destroy(): void
}


export const DEFAULT_PLAYBACK_RATE = 1
export const MEDIA_PLAYBACK_RATES = [0.75, 1, 1.25, 1.5, 1.75, 2] as const

function normalizePlaybackRate(rate: number): number {
  const parsed = Number(rate)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_PLAYBACK_RATE
}


export function html5PlayerController(video: HTMLMediaElement): PlayerController {
  return {
    currentTime: () => Number(video.currentTime) || 0,
    duration: () => Number(video.duration) || 0,
    playbackRate: () => normalizePlaybackRate(video.playbackRate),
    seek: seconds => {
      video.currentTime = Math.max(0, seconds)
    },
    setPlaybackRate: rate => {
      video.playbackRate = normalizePlaybackRate(rate)
    },
    play: () => void video.play(),
    pause: () => video.pause(),
    destroy: () => video.pause(),
  }
}
