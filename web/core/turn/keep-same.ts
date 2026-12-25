// MIT-licensed project file (not derived from DeepTutor sources).
const isPlain = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null &&
  Object.getPrototypeOf(value) === Object.prototype;

/** `now`, with everything in it that equals its counterpart in `before` replaced by that one. What
 *  has not changed is then the same object, all the way up to `before` itself. For plain data. */
export function keepSame<T>(before: unknown, now: T): T {
  if (Object.is(before, now)) return now;
  if (Array.isArray(before) && Array.isArray(now)) {
    const kept = now.map((item, index) => keepSame(before[index], item));
    return (kept.length === before.length && kept.every((item, index) => Object.is(item, before[index]))
      ? before : kept) as T;
  }
  if (!isPlain(before) || !isPlain(now)) return now;
  const keys = Object.keys(now);
  const kept = Object.fromEntries(keys.map((key) => [key, keepSame(before[key], now[key])]));
  return (keys.length === Object.keys(before).length &&
    keys.every((key) => key in before && Object.is(kept[key], before[key])) ? before : kept) as T;
}
