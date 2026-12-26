// MIT-licensed project file (not derived from DeepTutor sources).

/** Author values that stand for a missing name, not a person. */
const PLACEHOLDER_AUTHOR_NAMES = new Set([
  "unknown",
  "未知",
  "佚名",
  "n/a",
  "na",
  "none",
  "-",
  "—",
]);

export function isNoAuthor(name: string): boolean {
  const text = name.trim().toLowerCase();
  return !text || PLACEHOLDER_AUTHOR_NAMES.has(text);
}
