// MIT-licensed project file (not derived from DeepTutor sources).
/** The books an account read last. It is this browser's own record until the server keeps one; only
 *  this file and the shelf know that, so an interface stays as it is when the source changes. */
import { browserStorage } from "../storage";
import { readerUserId } from "./preferences";

export interface RecentBook { id: string; title: string }

const LIMIT = 20;
const CHANGED = "gradus:recent-books-changed";
const key = () => `gradus.reader.recent.${readerUserId() ?? "anonymous"}`;

/** The one read last comes first. */
export function recentBooks(): RecentBook[] {
  try {
    const kept: unknown = JSON.parse(browserStorage.readRaw("local", key()) ?? "[]");
    return (Array.isArray(kept) ? kept as (Partial<RecentBook> | null)[] : []).flatMap((one) =>
      typeof one?.id === "string" && typeof one.title === "string" ? [{ id: one.id, title: one.title }] : []);
  } catch {
    return [];
  }
}

function keep(books: RecentBook[]): void {
  browserStorage.writeRaw("local", key(), JSON.stringify(books.slice(0, LIMIT)));
  window.dispatchEvent(new Event(CHANGED));
}

export function rememberRead(id: string, title: string): void {
  keep([{ id, title }, ...recentBooks().filter((one) => one.id !== id)]);
}

/** The book was deleted, or is not open to this account any more. */
export function forgetRead(id: string): void {
  const books = recentBooks();
  if (books.some((one) => one.id === id)) keep(books.filter((one) => one.id !== id));
}

export function onRecentBooksChange(listener: () => void): () => void {
  window.addEventListener(CHANGED, listener);
  return () => window.removeEventListener(CHANGED, listener);
}
