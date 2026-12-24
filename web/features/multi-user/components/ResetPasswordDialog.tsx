// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useId, useState } from "react";
import { useTranslation } from "react-i18next";

import Modal from "@/components/common/Modal";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { inputClass } from "@/components/settings/shared";
import { resetUserPassword } from "@/lib/admin-api";

const TRANSLATABLE = new Set(["Password must be at least 8 characters"]);

/**
 * Admin reset of another account's password, wrapping
 * the existing PUT /users/{username}/password endpoint. The backend forces a
 * change at next sign-in; the dialog says so. Errors map to translated copy
 * with a generic fallback rather than showing raw server detail.
 */
export function ResetPasswordDialog({
  open,
  username,
  onClose,
  onSuccess,
}: {
  open: boolean;
  username: string;
  onClose: () => void;
  onSuccess: () => void;
}) {
  const { t } = useTranslation();
  const passwordHintId = useId();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const close = () => {
    if (busy) return;
    setPassword("");
    setConfirm("");
    setError("");
    onClose();
  };

  const submit = async () => {
    if (busy) return;
    setError("");
    if (password.length < 8) {
      setError(t("Password must be at least 8 characters"));
      return;
    }
    if (password !== confirm) {
      setError(t("Passwords do not match"));
      return;
    }
    setBusy(true);
    try {
      await resetUserPassword(username, password);
      setPassword("");
      setConfirm("");
      onSuccess();
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "";
      setError(TRANSLATABLE.has(message) ? t(message) : t("Failed to reset password"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal isOpen={open} onClose={close} title={t("Reset password")} width="sm">
      <form
        className="grid gap-4 p-5"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        <p className="text-sm text-[var(--muted-foreground)]">
          {t("Reset the password for {{username}}.", { username })}
        </p>
        {error && (
          <p role="alert" className="text-sm text-[var(--destructive)]">
            {error}
          </p>
        )}
        <div className="grid gap-1.5">
          <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
            {t("New password")}
            <input
              type="password"
              autoComplete="new-password"
              data-autofocus
              aria-describedby={passwordHintId}
              value={password}
              disabled={busy}
              onChange={(event) => setPassword(event.target.value)}
              className={inputClass}
            />
          </label>
          <span
            id={passwordHintId}
            className="text-xs text-[var(--muted-foreground)]"
          >
            {t("At least 8 characters.")}
          </span>
        </div>
        <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
          {t("Confirm new password")}
          <input
            type="password"
            autoComplete="new-password"
            value={confirm}
            disabled={busy}
            onChange={(event) => setConfirm(event.target.value)}
            className={inputClass}
          />
        </label>
        <p className="text-xs leading-relaxed text-[var(--muted-foreground)]">
          {t("The user must change this password at next sign-in.")}
        </p>
        <div className="flex flex-wrap justify-end gap-2">
          <OutlineButton size="md" disabled={busy} onClick={close}>
            {t("Cancel")}
          </OutlineButton>
          <OutlineButton
            size="md"
            type="submit"
            busy={busy}
            disabled={!password || !confirm}
          >
            {t("Reset password")}
          </OutlineButton>
        </div>
      </form>
    </Modal>
  );
}

export default ResetPasswordDialog;
