// MIT-licensed project file (not derived from DeepTutor sources).

/**
 * The app-wide keyboard-shortcut help dialog. One event opens the dialog mounted in the root layout; the shells'
 * existing hotkey handlers and the settings shell's own hook both route
 * through `handleShortcutHelpKey`, so no surface installs a second global
 * listener for the same keys.
 */

export const SHORTCUT_HELP_EVENT = "gradus:shortcut-help";

/** Open the help dialog from anywhere (the General tab's View button). */
export function openShortcutHelp(): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent(SHORTCUT_HELP_EVENT));
}

/** Typing surfaces own their keys: `?` in a field is text, not a command. */
export function isEditableKeyboardTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    Boolean(target.isContentEditable)
  );
}

/**
 * `?` (Shift+/) or Ctrl/⌘ + / opens the help dialog. Returns true when the
 * event was consumed so the caller's remaining shortcuts stay untouched.
 */
export function handleShortcutHelpKey(event: KeyboardEvent): boolean {
  if (event.defaultPrevented || event.altKey) return false;
  if (isEditableKeyboardTarget(event.target)) return false;
  const mod = event.ctrlKey || event.metaKey;
  const question = event.key === "?" && !mod;
  const slash = event.key === "/" && mod;
  if (!question && !slash) return false;
  event.preventDefault();
  openShortcutHelp();
  return true;
}
