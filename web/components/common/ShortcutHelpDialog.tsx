// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";

import Modal from "@/components/common/Modal";
import { SHORTCUT_HELP_EVENT } from "@/lib/shortcut-help";

// One combo per row, rendered as a single <kbd>. "/" separates
// the platform variants inside a combo; it is not a key of its own.
const SHORTCUT_ROWS = [
  { label: "Search", combo: "Ctrl / ⌘ K" },
  { label: "Find in this conversation", combo: "Ctrl / ⌘ F" },
  { label: "New chat", combo: "Ctrl / ⌘ ⇧ O" },
  { label: "Send", combo: "Enter" },
  { label: "New line", combo: "Shift Enter" },
  { label: "Close panel or dialog", combo: "Esc" },
] as const;

/**
 * The keyboard-shortcut help, mounted once in the root layout so every
 * surface (workspace shells and the settings pages) opens the same dialog.
 * It listens for the open event only — the key matching lives in the shells'
 * hotkey handlers and `useShortcutHelpHotkey`.
 */
export default function ShortcutHelpDialog() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);

  useEffect(() => {
    const onOpen = () => setOpen(true);
    window.addEventListener(SHORTCUT_HELP_EVENT, onOpen);
    return () => window.removeEventListener(SHORTCUT_HELP_EVENT, onOpen);
  }, []);

  return (
    <Modal
      isOpen={open}
      onClose={() => setOpen(false)}
      title={t("Keyboard shortcuts")}
      width="sm"
    >
      <div className="p-5">
        <table className="w-full border-collapse text-sm">
          <caption className="sr-only">{t("Keyboard shortcuts")}</caption>
          <tbody>
            {SHORTCUT_ROWS.map((row) => (
              <tr key={row.label}>
                <td className="border-b border-[color-mix(in_srgb,var(--border)_55%,transparent)] py-2.5 pr-4 text-[var(--foreground)]">
                  {t(row.label)}
                </td>
                <td className="border-b border-[color-mix(in_srgb,var(--border)_55%,transparent)] py-2.5 text-right">
                  <kbd className="rounded border border-[var(--border)] bg-[var(--background)] px-1.5 py-0.5 font-mono text-xs text-[var(--muted-foreground)]">
                    {row.combo}
                  </kbd>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Modal>
  );
}
