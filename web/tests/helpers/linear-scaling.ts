// MIT-licensed project file (not derived from DeepTutor sources).
import { expect } from 'vitest'

/**
 * Fails when `run` grows clearly faster than its input between `size / 8` and `size`.
 *
 * Eight times the input costs about 8 times as much when linear and 64 times when
 * quadratic; the limit sits between them. Comparing the machine with itself, and keeping
 * the best of several rounds, takes its load out of the verdict.
 */
export function expectLinearScaling(
  run: (input: string) => unknown,
  build: (size: number) => string,
  size: number
): void {
  const small = build(size / 8)
  const large = build(size)
  const elapsed = (input: string) => {
    const start = performance.now()
    run(input)
    return performance.now() - start
  }
  for (let i = 0; i < 20; i++) run(small) // compile outside the measurement
  let bestSmall = Infinity
  let bestLarge = Infinity
  for (let round = 0; round < 10; round++) {
    // The short run is brief: repeat it so that the clock resolves it.
    for (let i = 0; i < 4; i++) bestSmall = Math.min(bestSmall, elapsed(small))
    bestLarge = Math.min(bestLarge, elapsed(large))
    if (bestLarge < 24 * bestSmall) return
    if (round >= 2 && bestLarge > 1_000) break // no load makes milliseconds this slow three times
  }
  expect(bestLarge / bestSmall, `8x the input: ${bestSmall} ms -> ${bestLarge} ms`).toBeLessThan(24)
}
