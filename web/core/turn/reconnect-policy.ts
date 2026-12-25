// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/features/chat/transport/reconnect-policy.ts.
const BASE_DELAY_MS = 250;
const MAX_DELAY_MS = 8_000;
const IDLE_ATTEMPT_LIMIT = 5;
/** The server is there and asks to come back. Without a message waiting to go out, this is
 *  worth about 45 seconds; who sends one decides itself how long to wait. */
const BUSY_ATTEMPT_LIMIT = 10;

export function reconnectDelay(
  attempt: number,
  random: () => number = Math.random,
): number {
  const exponential = Math.min(
    MAX_DELAY_MS,
    BASE_DELAY_MS * 2 ** Math.max(0, attempt),
  );
  const jitter = 0.8 + Math.min(1, Math.max(0, random())) * 0.4;
  return Math.round(exponential * jitter);
}

export function shouldReconnect(input: {
  attempt: number;
  activeTurnId: string | null;
  pageVisible: boolean;
  isServerBusy?: boolean;
}): boolean {
  if (!input.pageVisible && !input.activeTurnId) return false;
  const limit = input.isServerBusy ? BUSY_ATTEMPT_LIMIT : IDLE_ATTEMPT_LIMIT;
  return Boolean(input.activeTurnId) || input.attempt < limit;
}
