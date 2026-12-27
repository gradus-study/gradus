// MIT-licensed project file (not derived from DeepTutor sources).
/**
 * The toasts a page raises, read from the real notification channel the
 * toast viewport listens on. Recording stops when the current test ends.
 */
import { onTestFinished } from "vitest";
import { type Notification, subscribeNotifications } from "@/lib/notifications";

export function recordToasts() {
  const seen: Notification[] = [];
  const stop = subscribeNotifications((toast) => seen.push(toast));
  onTestFinished(stop);
  return {
    /** Each toast as `[message, { tone, durationMs }]`, oldest first. */
    shown: () =>
      seen.map(({ message, tone, durationMs }) => [message, { tone, durationMs }] as const),
    messages: () => seen.map(({ message }) => message),
    clear: () => {
      seen.length = 0;
    },
  };
}
