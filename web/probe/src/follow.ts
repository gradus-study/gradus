// MIT-licensed project file (not derived from DeepTutor sources).
import { onScopeDispose, shallowRef } from "vue";
import type { Readable } from "../../core/store";

/** What core/ shows, for a template. */
export function follow<T>(readable: Readable<T>) {
  const value = shallowRef(readable.get());
  onScopeDispose(readable.subscribe(() => void (value.value = readable.get())));
  return value;
}
