"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/app/(utility)/profile/page.tsx.

import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";

import Modal from "@/components/common/Modal";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { inputClass } from "@/components/settings/shared";
import { changeOwnPassword } from "@/lib/profile-api";
import { profileErrorText } from "@/lib/profile-errors";

/**
 * The change-password dialog (also used by the profile page): current/new/confirm fields with the existing validation
 * and translated errors, autocomplete attributes and focus on the first
 * field. On success the parent closes it and shows the success feedback.
 */
export function PasswordDialog({
  open,
  onClose,
  onSuccess,
}: {
  open: boolean;
  onClose: () => void;
  onSuccess: () => void;
}) {
  const { t } = useTranslation();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const close = useCallback(() => {
    if (busy) return;
    setError(null);
    setCurrentPassword("");
    setNewPassword("");
    setConfirmPassword("");
    onClose();
  }, [busy, onClose]);

  const submit = useCallback(async () => {
    setError(null);
    if (newPassword.length < 8) {
      setError(t("Password must be at least 8 characters"));
      return;
    }
    if (newPassword !== confirmPassword) {
      setError(t("Passwords do not match"));
      return;
    }
    setBusy(true);
    try {
      await changeOwnPassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      onSuccess();
    } catch (reason) {
      setError(profileErrorText(t, reason, "Failed to change password"));
    } finally {
      setBusy(false);
    }
  }, [confirmPassword, currentPassword, newPassword, onSuccess, t]);

  return (
    <Modal isOpen={open} onClose={close} title={t("Change password")} width="sm">
      <form
        className="grid gap-4 p-5"
        onSubmit={(event) => {
          event.preventDefault();
          void submit();
        }}
      >
        {error && (
          <p role="alert" className="text-sm text-[var(--destructive)]">
            {error}
          </p>
        )}
        <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
          {t("Current password")}
          <input
            type="password"
            autoComplete="current-password"
            data-autofocus
            value={currentPassword}
            disabled={busy}
            onChange={(event) => setCurrentPassword(event.target.value)}
            className={inputClass}
          />
        </label>
        <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
          {t("New password")}
          <input
            type="password"
            autoComplete="new-password"
            value={newPassword}
            disabled={busy}
            onChange={(event) => setNewPassword(event.target.value)}
            className={inputClass}
          />
        </label>
        <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
          {t("Confirm new password")}
          <input
            type="password"
            autoComplete="new-password"
            value={confirmPassword}
            disabled={busy}
            onChange={(event) => setConfirmPassword(event.target.value)}
            className={inputClass}
          />
        </label>
        <div className="flex flex-wrap justify-end gap-2">
          <OutlineButton size="md" disabled={busy} onClick={close}>
            {t("Cancel")}
          </OutlineButton>
          <OutlineButton
            size="md"
            type="submit"
            busy={busy}
            disabled={!currentPassword || !newPassword || !confirmPassword}
          >
            {t("Update password")}
          </OutlineButton>
        </div>
      </form>
    </Modal>
  );
}

export default PasswordDialog;
