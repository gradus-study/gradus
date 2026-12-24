// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useId, useState } from "react";
import { useTranslation } from "react-i18next";

import Modal from "@/components/common/Modal";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { inputClass } from "@/components/settings/shared";
import { createUser, setUserRole } from "@/lib/admin-api";
import { createUserErrorText } from "@/lib/admin-errors";
import type { AccountRole } from "@/lib/account-role";

/**
 * Create one account with a role choice. The backend
 * only creates ordinary users, so "Administrator" creates the account first
 * and then calls the existing set-role endpoint. If that second call fails
 * the account stays a regular user and the dialog says so explicitly — the
 * admin can retry the role from the detail page. No backend change.
 */
export function AddUserDialog({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: () => void;
}) {
  const { t } = useTranslation();
  const passwordHintId = useId();
  const displayNameHintId = useId();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [role, setRole] = useState<AccountRole>("user");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [roleError, setRoleError] = useState("");

  const close = () => {
    if (busy) return;
    setUsername("");
    setPassword("");
    setDisplayName("");
    setRole("user");
    setError("");
    setRoleError("");
    onClose();
  };

  const submit = async () => {
    if (busy) return;
    setError("");
    const name = username.trim();
    if (!name) {
      setError(t("Username is required."));
      return;
    }
    if (password.length < 8) {
      setError(t("Password must be at least 8 characters"));
      return;
    }
    setBusy(true);
    try {
      await createUser(name, password, displayName.trim());
    } catch (reason) {
      setError(createUserErrorText(t, reason));
      setBusy(false);
      return;
    }
    if (role === "admin") {
      try {
        await setUserRole(name, "admin");
      } catch (reason) {
        // The account exists as a regular user; surface the role failure.
        setRoleError(
          t(
            "The account was created, but assigning the admin role failed: {{error}}. It remains a regular user.",
            { error: reason instanceof Error ? reason.message : t("Failed to update role") },
          ),
        );
        onCreated();
        setBusy(false);
        return;
      }
    }
    onCreated();
    close();
  };

  return (
    <Modal isOpen={open} onClose={close} title={t("Add user")} width="sm">
      {roleError ? (
        <div className="grid gap-4 p-5">
          <p role="alert" className="text-sm leading-relaxed text-[var(--destructive)]">
            {roleError}
          </p>
          <div className="flex justify-end">
            <OutlineButton size="md" onClick={close}>
              {t("Close")}
            </OutlineButton>
          </div>
        </div>
      ) : (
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
            {t("Username")}
            <input
              type="text"
              autoComplete="off"
              data-autofocus
              value={username}
              disabled={busy}
              onChange={(event) => setUsername(event.target.value)}
              className={inputClass}
            />
          </label>
          <div className="grid gap-1.5">
            <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
              {t("Password")}
              <input
                type="password"
                autoComplete="new-password"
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
          <div className="grid gap-1.5">
            <label className="grid gap-1.5 text-sm text-[var(--muted-foreground)]">
              <span>
                {t("Display name")}{" "}
                <span className="text-xs">{t("(optional)")}</span>
              </span>
              <input
                type="text"
                autoComplete="nickname"
                maxLength={40}
                aria-describedby={displayNameHintId}
                value={displayName}
                disabled={busy}
                onChange={(event) => setDisplayName(event.target.value)}
                className={inputClass}
              />
            </label>
            <span
              id={displayNameHintId}
              className="text-xs text-[var(--muted-foreground)]"
            >
              {t("Leave blank to show the username.")}
            </span>
          </div>
          <fieldset className="grid gap-1.5">
            <legend className="text-sm text-[var(--muted-foreground)]">
              {t("Role")}
            </legend>
            <div
              className="inline-flex gap-1 rounded-lg bg-[var(--muted)]/50 p-0.5"
              role="group"
              aria-label={t("Role")}
            >
              {(["user", "admin"] as const).map((value) => (
                <button
                  key={value}
                  type="button"
                  disabled={busy}
                  aria-pressed={role === value}
                  onClick={() => setRole(value)}
                  className={`rounded-md px-3 py-1.5 text-sm font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:cursor-not-allowed disabled:opacity-45 ${
                    role === value
                      ? "bg-[var(--card)] text-[var(--foreground)] shadow-sm"
                      : "text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                  }`}
                >
                  {value === "admin" ? t("Administrator") : t("User")}
                </button>
              ))}
            </div>
          </fieldset>
          <div className="flex flex-wrap justify-end gap-2">
            <OutlineButton size="md" disabled={busy} onClick={close}>
              {t("Cancel")}
            </OutlineButton>
            <OutlineButton size="md" type="submit" busy={busy}>
              {t("Create")}
            </OutlineButton>
          </div>
        </form>
      )}
    </Modal>
  );
}

export default AddUserDialog;
