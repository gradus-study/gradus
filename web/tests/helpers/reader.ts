// MIT-licensed project file (not derived from DeepTutor sources).

import { act, getConfig } from "@testing-library/react";
import { expect, it, vi } from "vitest";

/** Consecutive idle ticks before the column counts as settled. */
const QUIET_TICKS = 2;

/**
 * Wait until the reader has no page still in flight.
 *
 * Scroll mode requests every page on mount, so several `getPage` promises can
 * still be pending while a test only waits for the first heading. A page that
 * resolves after the last assertion would update React outside act, and
 * `tests/setup/rendered.ts` turns that into a test failure. Specs that render
 * `ReaderScreen` register their tests through `readerTest` (and may also keep
 * an `afterEach` safety net) so late pages land inside an act-wrapped wait.
 *
 * Each tick runs inside `act` and spans a macrotask, so a resolution is
 * attributed to the act scope even when it arrives between two polls. A
 * `waitFor`-only loop leaves that gap open: `waitFor` wraps its callback, not
 * the whole wait, and that is exactly the window the flaky CI run fell into.
 *
 * The query is empty when no reader is mounted, so the helper is harmless in
 * tests that render something else in the same file.
 */
export async function settleReaderPages(): Promise<void> {
  const busyPages = () =>
    Array.from(
      document.querySelectorAll<HTMLElement>(
        '[data-reader-page-id][aria-busy="true"]',
      ),
    );
  // The deadline is the same wall-clock cap every other condition wait uses
  // (`configure({ asyncUtilTimeout })` in the shared setup), so a busy worker
  // cannot make this helper the one place that gives up early.
  const deadline = Date.now() + getConfig().asyncUtilTimeout;
  let quietTicks = 0;

  while (Date.now() < deadline) {
    quietTicks = busyPages().length === 0 ? quietTicks + 1 : 0;
    if (quietTicks >= QUIET_TICKS) return;
    await act(async () => {
      // A test that leaves fake timers installed must not deadlock the wait.
      // The text column gathers its wishes for a few ticks before it asks, so
      // the clock has to move, not only the microtask queue.
      if (vi.isFakeTimers()) await vi.advanceTimersByTimeAsync(50);
      else await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }

  // Name the pages that never landed instead of failing with a bare timeout.
  expect(busyPages().map((element) => element.dataset.readerPageId)).toEqual([]);
}

/**
 * `it` for specs that render the reader.
 *
 * Settling before the test returns — not only in `afterEach` — closes the gap
 * in which a page can resolve between the body's last assertion and the
 * harness cleanup. That resolution would update React outside act, and this
 * suite turns the warning into a thrown error.
 */
export function readerTest(name: string, body: () => unknown): void {
  it(name, async () => {
    await body();
    await settleReaderPages();
  });
}

