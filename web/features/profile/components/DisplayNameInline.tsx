// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useState } from "react";
import { Pencil } from "lucide-react";
import { useTranslation } from "react-i18next";

import { inputClass } from "@/components/settings/shared";
import { setOwnDisplayName } from "@/lib/profile-api";
import { displayNameErrorText } from "@/lib/profile-errors";

/**
 * The profile header's display name: shown large and
 * bold with a pencil button that switches to an inline edit. Enter saves,
 * Esc cancels, validation errors show inline, and an empty value clears the
 * name (falling back to the login username). The parent refreshes the cached
 * auth status on save so the sidebar picks up the new name without a reload.
 */
export function DisplayNameInline({
  displayName,
  username,
  onSaved,
}: {
  displayName: string | null | undefined;
  username: string;
  onSaved: (value: string | null) => void;
}) {
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const startEdit = useCallback(() => {
    setValue(displayName ?? "");
    setError(null);
    setEditing(true);
  }, [displayName]);

  const cancel = useCallback(() => {
    if (busy) return;
    setEditing(false);
    setError(null);
  }, [busy]);

  const save = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      const saved = await setOwnDisplayName(value.trim());
      onSaved(saved);
      setEditing(false);
    } catch (reason) {
      setError(displayNameErrorText(t, reason));
    } finally {
      setBusy(false);
    }
  }, [onSaved, t, value]);

  if (editing) {
    return (
      <span className="grid min-w-0 gap-1">
        <input
          type="text"
          autoFocus
          maxLength={40}
          autoComplete="nickname"
          aria-label={t("Display name")}
          value={value}
          disabled={busy}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              void save();
            } else if (event.key === "Escape") {
              event.preventDefault();
              cancel();
            }
          }}
          className={`${inputClass} max-w-[280px] text-base font-semibold`}
        />
        {error ? (
          <span role="alert" className="text-xs text-[var(--destructive)]">
            {error}
          </span>
        ) : (
          <span className="text-xs text-[var(--muted-foreground)]">
            {t("1-40 characters. Leave empty to clear.")}
          </span>
        )}
      </span>
    );
  }

  return (
    <span className="flex min-w-0 items-center gap-2">
      <span className="truncate text-xl font-bold text-[var(--foreground)]">
        {displayName?.trim() || username}
      </span>
      <button
        type="button"
        aria-label={t("Change display name")}
        onClick={startEdit}
        className="shrink-0 rounded-md p-1.5 text-[var(--muted-foreground)] transition-colors hover:bg-[var(--muted)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
      >
        <Pencil size={15} strokeWidth={1.8} aria-hidden />
      </button>
    </span>
  );
}

export default DisplayNameInline;
