// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, ShieldCheck } from "lucide-react";
import { useTranslation } from "react-i18next";

import { UserAvatar } from "@/components/UserAvatar";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { OutlineButton } from "@/components/settings/OutlineButton";
import { SettingRow, SettingSection } from "@/components/settings/shared";
import { fetchAuthStatus } from "@/lib/auth";
import { deleteUser, listUsers, setUserRole, type UserRecord } from "@/lib/admin-api";
import { displayNameOf } from "@/lib/display-name";
import { UserAccessSections } from "./UserAccessSections";
import { ResetPasswordDialog } from "./ResetPasswordDialog";

/**
 * The single user detail page, replacing the old
 * expand-in-place assignment editor. One component for every admin: a header,
 * an Account section (role / password / delete), and the Access + Books
 * sections for user accounts (five section-only dialogs that save immediately).
 * Admin accounts receive the main workspace, so
 * those sections collapse into one localized note and no grant request fires.
 * Access settings apply to ordinary accounts.
 */
export function UserDetailPage({ userId }: { userId: string }) {
  const { t } = useTranslation();
  const router = useRouter();
  const [users, setUsers] = useState<UserRecord[]>([]);
  const [user, setUser] = useState<UserRecord | null>(null);
  const [currentUser, setCurrentUser] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [feedback, setFeedback] = useState("");

  const [roleConfirmOpen, setRoleConfirmOpen] = useState(false);
  const [roleBusy, setRoleBusy] = useState(false);
  const [resetOpen, setResetOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteBusy, setDeleteBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [status, list] = await Promise.all([fetchAuthStatus(), listUsers()]);
      setCurrentUser(status?.username ?? null);
      setUsers(list);
      setUser(list.find((item) => item.id === userId) ?? null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : t("Failed to load user"));
    } finally {
      setLoading(false);
    }
  }, [userId, t]);

  useEffect(() => {
    void load();
  }, [load]);

  const isSelf = Boolean(user && currentUser === user.username);
  const isAdmin = user?.role === "admin";
  const targetRole = isAdmin ? "user" : "admin";
  const targetRoleLabel = t(targetRole === "admin" ? "Administrator" : "User");

  const changeRole = async () => {
    if (!user || roleBusy) return;
    setRoleBusy(true);
    setActionError("");
    try {
      await setUserRole(user.username, targetRole);
      setUser({ ...user, role: targetRole });
      setUsers((prev) =>
        prev.map((item) =>
          item.username === user.username ? { ...item, role: targetRole } : item,
        ),
      );
      setRoleConfirmOpen(false);
      setFeedback(t("Role updated"));
    } catch (reason) {
      setRoleConfirmOpen(false);
      setActionError(reason instanceof Error ? reason.message : t("Failed to update role"));
    } finally {
      setRoleBusy(false);
    }
  };

  const removeUser = async () => {
    if (!user || deleteBusy) return;
    setDeleteBusy(true);
    setActionError("");
    try {
      await deleteUser(user.username);
      router.push("/admin/users");
    } catch (reason) {
      setDeleteOpen(false);
      setActionError(reason instanceof Error ? reason.message : t("Failed to delete user"));
      setDeleteBusy(false);
    }
  };

  if (loading) {
    return <div className="min-h-48 animate-pulse rounded-xl bg-[var(--muted)]/30" aria-busy="true" />;
  }

  if (error || !user) {
    return (
      <div className="space-y-4">
        <h1 className="text-xl font-semibold text-[var(--foreground)]">
          {error || t("User not found")}
        </h1>
        <Link
          href="/admin/users"
          className="inline-flex items-center gap-1.5 text-sm underline underline-offset-4 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
        >
          <ArrowLeft size={15} aria-hidden />
          {t("Back to users")}
        </Link>
      </div>
    );
  }

  return (
    <div data-admin-user-detail={user.id}>
      <Link
        href="/admin/users"
        className="mb-5 inline-flex items-center gap-1.5 text-sm text-[var(--muted-foreground)] hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
      >
        <ArrowLeft size={15} aria-hidden />
        {t("Back to users")}
      </Link>

      <header className="mb-8 flex items-center gap-4">
        <UserAvatar
          username={user.username}
          displayName={user.display_name}
          userId={user.id}
          avatar={user.avatar}
          role={user.role}
          size={56}
        />
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="truncate text-xl font-semibold text-[var(--foreground)]">
              {displayNameOf(user)}
            </h1>
            {isAdmin && (
              <span className="inline-flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-0.5 text-xs font-medium text-amber-600 dark:text-amber-400">
                <ShieldCheck size={12} strokeWidth={2} aria-hidden />
                {t("Administrator")}
              </span>
            )}
          </div>
          <p className="mt-0.5 truncate text-sm text-[var(--muted-foreground)]">
            {user.username}
          </p>
        </div>
      </header>

      {actionError && (
        <p role="alert" className="mb-4 rounded-lg border border-[var(--destructive)]/30 bg-[var(--destructive)]/10 px-4 py-3 text-sm text-[var(--destructive)]">
          {actionError}
        </p>
      )}
      {feedback && !actionError && (
        <p role="status" className="mb-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-700 dark:text-emerald-300">
          {feedback}
        </p>
      )}

      <SettingSection title={t("Account")}>
        <SettingRow
          title={t("Role")}
          control={
            <div className="flex items-center gap-3">
              <span className="text-sm text-[var(--muted-foreground)]">
                {t(isAdmin ? "Administrator" : "User")}
              </span>
              <OutlineButton
                size="sm"
                disabled={isSelf}
                onClick={() => {
                  setFeedback("");
                  setRoleConfirmOpen(true);
                }}
              >
                {t("Change")}
              </OutlineButton>
            </div>
          }
        />
        <SettingRow
          title={t("Password")}
          control={
            <div className="flex items-center gap-3">
              <span aria-hidden className="text-sm tracking-widest text-[var(--muted-foreground)]">
                ••••••
              </span>
              <OutlineButton
                size="sm"
                onClick={() => {
                  setFeedback("");
                  setResetOpen(true);
                }}
              >
                {t("Reset password")}
              </OutlineButton>
            </div>
          }
        />
      </SettingSection>

      <UserAccessSections
        userId={user.id}
        username={user.username}
        isAdmin={isAdmin}
      />

      <SettingSection title={t("Delete user")}>
        <SettingRow
          title={t("Delete user")}
          description={t("This permanently removes the account and its assignments. This cannot be undone.")}
          control={
            <button
              type="button"
              disabled={isSelf}
              onClick={() => setDeleteOpen(true)}
              className="inline-flex shrink-0 items-center rounded-lg border border-[var(--destructive)]/40 px-3 py-1.5 text-sm font-medium text-[var(--destructive)] transition-colors hover:bg-[var(--destructive)]/10 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:opacity-50"
            >
              {t("Delete")}
            </button>
          }
        />
      </SettingSection>

      <ConfirmDialog
        open={roleConfirmOpen}
        title={t("Change role")}
        confirmLabel={t("Change")}
        busy={roleBusy}
        onConfirm={() => void changeRole()}
        onCancel={() => setRoleConfirmOpen(false)}
      >
        <p>
          {t("Change the role of {{username}} to {{role}}?", {
            username: user.username,
            role: targetRoleLabel,
          })}
        </p>
        <p className="mt-3 text-sm text-[var(--muted-foreground)]">
          {targetRole === "admin"
            ? t("Admins can manage users and assignments, and work in the shared main workspace.")
            : t("They will lose access to the admin area and switch to their own assigned workspace.")}
        </p>
      </ConfirmDialog>

      <ResetPasswordDialog
        open={resetOpen}
        username={user.username}
        onClose={() => setResetOpen(false)}
        onSuccess={() => {
          setResetOpen(false);
          setFeedback(t("Password reset"));
        }}
      />

      <ConfirmDialog
        open={deleteOpen}
        title={t("Delete user")}
        tone="danger"
        confirmLabel={t("Delete user")}
        busyLabel={t("Deleting…")}
        busy={deleteBusy}
        onConfirm={() => void removeUser()}
        onCancel={() => setDeleteOpen(false)}
      >
        <p>
          {t("This permanently removes the account and its assignments. This cannot be undone.")}
        </p>
      </ConfirmDialog>
    </div>
  );
}

export default UserDetailPage;
