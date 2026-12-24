"use client";
// Modified by the Gradus project, 2026.

import { SettingsPageHeader } from "@/components/settings/shared";
import { OutlineButton, OutlineLink } from "@/components/settings/OutlineButton";
import { useEffect, useState, useCallback } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslation } from "react-i18next";
import { fetchAuthStatus } from "@/lib/auth";
import {
  deleteUsers,
  listUsers,
  deleteUser,
  importUsers,
  type UserRecord,
  type UserImportResult,
} from "@/lib/admin-api";
import { UserAvatar } from "@/components/UserAvatar";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { AddUserDialog } from "@/features/multi-user/components/AddUserDialog";
import { ResetPasswordDialog } from "@/features/multi-user/components/ResetPasswordDialog";
import { UserActionMenu } from "@/features/multi-user/components/UserActionMenu";
import { filterUsersByQuery } from "@/lib/admin-users";
import { displayNameOf } from "@/lib/display-name";
import {
  KeyRound,
  Search,
  ShieldCheck,
  Trash2,
  Upload,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import { formatDate as formatLocaleDate, type Language } from "@/lib/datetime";

// Delegates to the shared locale mapping so a new UI language only has to be
// taught to lib/datetime; the guard here is for the empty or unparseable
// created_at that Intl would throw on.
function formatDate(iso: string, lang: Language): string {
  if (!iso) return "—";
  try {
    return formatLocaleDate(new Date(iso), lang);
  } catch {
    return "—";
  }
}

const focusRing =
  "focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]";

export default function AdminUsersPage() {
  const router = useRouter();
  const { t, i18n } = useTranslation();
  const lang: Language = i18n.language?.startsWith("zh") ? "zh" : "en";
  const [currentUser, setCurrentUser] = useState<string | null>(null);
  const [users, setUsers] = useState<UserRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [showCreateDialog, setShowCreateDialog] = useState(false);
  const [showImportDialog, setShowImportDialog] = useState(false);
  const [query, setQuery] = useState("");
  const [selectedUsernames, setSelectedUsernames] = useState<string[]>([]);
  const [showBatchDeleteConfirm, setShowBatchDeleteConfirm] = useState(false);
  const [batchDeleteBusy, setBatchDeleteBusy] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<UserRecord | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [resetTarget, setResetTarget] = useState<UserRecord | null>(null);
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importSubmitting, setImportSubmitting] = useState(false);
  const [importError, setImportError] = useState("");
  const [importResult, setImportResult] = useState<UserImportResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await listUsers();
      setUsers(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : t("Failed to load users"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    fetchAuthStatus().then((status) => {
      if (!status?.authenticated) {
        router.replace("/login");
        return;
      }
      if (status.role !== "admin") {
        router.replace("/");
        return;
      }
      setCurrentUser(status.username ?? null);
      void load();
    });
  }, [router, load]);

  function openImportDialog() {
    setImportFile(null);
    setImportError("");
    setImportResult(null);
    setImportSubmitting(false);
    setShowImportDialog(true);
  }

  function closeImportDialog() {
    if (importSubmitting) return;
    setShowImportDialog(false);
  }

  async function handleSingleDelete() {
    if (!deleteTarget || deleteBusy) return;
    setDeleteBusy(true);
    setActionError("");
    try {
      await deleteUser(deleteTarget.username);
      setDeleteTarget(null);
      await load();
    } catch (e) {
      setDeleteTarget(null);
      setActionError(e instanceof Error ? e.message : t("Failed to delete user"));
    } finally {
      setDeleteBusy(false);
    }
  }

  async function handleImportSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (importSubmitting) return;
    if (!importFile) {
      setImportError(t("Select a CSV file."));
      return;
    }
    setImportSubmitting(true);
    setImportError("");
    try {
      const result = await importUsers(importFile);
      setImportResult(result);
      await load();
    } catch (e) {
      setImportError(e instanceof Error ? e.message : t("Failed to import users"));
    } finally {
      setImportSubmitting(false);
    }
  }

  function toggleSelectedUsername(username: string) {
    setSelectedUsernames((current) =>
      current.includes(username)
        ? current.filter((item) => item !== username)
        : [...current, username],
    );
  }

  async function handleBatchDeleteConfirm() {
    if (batchDeleteBusy || selectedUsernames.length === 0) return;
    setBatchDeleteBusy(true);
    setActionError("");
    try {
      const result = await deleteUsers(selectedUsernames);
      const failed = new Set(
        result.results.filter((item) => !item.ok).map((item) => item.username),
      );
      setSelectedUsernames((current) =>
        current.filter((username) => failed.has(username)),
      );
      setShowBatchDeleteConfirm(false);
      await load();
      if (failed.size > 0) {
        setActionError(
          t("{{count}} users could not be deleted: {{users}}", {
            count: failed.size,
            users: [...failed].join(", "),
          }),
        );
      }
    } catch (e) {
      setShowBatchDeleteConfirm(false);
      setActionError(e instanceof Error ? e.message : t("Failed to delete users"));
    } finally {
      setBatchDeleteBusy(false);
    }
  }

  useEffect(() => {
    if (selectedUsernames.length === 0) return;
    const usernames = new Set(users.map((user) => user.username));
    setSelectedUsernames((current) => {
      const retained = current.filter((username) => usernames.has(username));
      return retained.length === current.length ? current : retained;
    });
  }, [users, selectedUsernames]);

  const normalizedQuery = query.trim().toLowerCase();
  const filteredUsers = filterUsersByQuery(users, query);
  const selectableFilteredUsers = filteredUsers.filter(
    (user) => user.username !== currentUser,
  );
  const selectedUsernameSet = new Set(selectedUsernames);
  const allFilteredSelected =
    selectableFilteredUsers.length > 0 &&
    selectableFilteredUsers.every((user) =>
      selectedUsernameSet.has(user.username),
    );
  const anySelected = selectedUsernames.length > 0;
  // Quiet by default: the checkbox column surfaces on hover/focus, and stays
  // visible once anything is selected so the bulk action is discoverable.
  const checkboxVisibility = anySelected
    ? "opacity-100"
    : "opacity-0 group-hover/row:opacity-100 focus-visible:opacity-100";

  function toggleSelectAllFiltered() {
    const displayed = new Set(
      selectableFilteredUsers.map((user) => user.username),
    );
    setSelectedUsernames((current) =>
      allFilteredSelected
        ? current.filter((username) => !displayed.has(username))
        : [
            ...current,
            ...selectableFilteredUsers
              .map((user) => user.username)
              .filter((username) => !current.includes(username)),
          ],
    );
  }

  return (
    <div data-admin-users>
      <SettingsPageHeader
        title={t("Settings tab users")}
        actions={
          <div className="flex items-center gap-2">
            <OutlineLink
              href="/admin/users/default-grant"
              size="md"
              icon={<ShieldCheck size={14} strokeWidth={1.7} aria-hidden />}
            >
              {t("Default authorization")}
            </OutlineLink>
            <button
              type="button"
              onClick={() => setShowCreateDialog(true)}
              className={`flex items-center gap-1.5 rounded-lg bg-[var(--foreground)] px-3 py-1.5 text-sm font-medium text-[var(--background)] transition-opacity hover:opacity-90 ${focusRing}`}
            >
              <UserPlus size={14} aria-hidden />
              {t("Add user")}
            </button>
            <OutlineButton
              size="md"
              icon={<Upload size={14} strokeWidth={1.7} aria-hidden />}
              onClick={openImportDialog}
            >
              {t("Import users")}
            </OutlineButton>
          </div>
        }
      />

      {actionError && (
        <div
          role="alert"
          className="mb-4 rounded-lg border border-[var(--destructive)]/30 bg-[var(--destructive)]/10 px-4 py-3 text-sm text-[var(--destructive)]"
        >
          {actionError}
        </div>
      )}

      {!loading && !error && users.length > 0 && (
        <div className="mb-4 flex items-center gap-3">
          <div className="relative flex-1">
            <Search
              size={14}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]"
              aria-hidden
            />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={t("Search users…")}
              aria-label={t("Search users")}
              className="w-full rounded-lg border border-[var(--border)] bg-[var(--card)] py-2 pl-9 pr-3 text-sm text-[var(--foreground)] placeholder:text-[var(--muted-foreground)] outline-hidden transition-colors focus:border-[var(--ring)]"
            />
          </div>
          <span className="shrink-0 text-xs text-[var(--muted-foreground)]">
            {normalizedQuery
              ? t("{{filtered}} of {{total}}", {
                  filtered: filteredUsers.length,
                  total: users.length,
                })
              : t(users.length === 1 ? "{{count}} user" : "{{count}} users", {
                  count: users.length,
                })}
          </span>
        </div>
      )}

      {!loading && !error && anySelected && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--border)] bg-[var(--card)] px-4 py-3">
          <span className="text-sm text-[var(--muted-foreground)]">
            {t("{{count}} users selected", { count: selectedUsernames.length })}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setSelectedUsernames([])}
              className={`rounded-lg px-3 py-1.5 text-sm text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)] ${focusRing}`}
            >
              {t("Clear selection")}
            </button>
            <button
              type="button"
              onClick={() => setShowBatchDeleteConfirm(true)}
              className={`flex items-center gap-1.5 rounded-lg border border-[var(--destructive)]/40 px-3 py-1.5 text-sm text-[var(--destructive)] transition-colors hover:bg-[var(--destructive)]/10 ${focusRing}`}
            >
              <Trash2 size={14} aria-hidden />
              {t("Delete selected")}
            </button>
          </div>
        </div>
      )}

      <div className="rounded-2xl border border-[var(--border)] bg-[var(--card)] shadow-sm">
        {loading ? (
          <div className="divide-y divide-[var(--border)]" aria-hidden>
            {[0, 1, 2].map((row) => (
              <div key={row} className="flex animate-pulse items-center gap-3 px-4 py-3">
                <div className="h-8 w-8 rounded-full bg-[var(--muted)]/60" />
                <div className="flex-1 space-y-2">
                  <div className="h-3 w-36 rounded bg-[var(--muted)]/60" />
                  <div className="h-2.5 w-24 rounded bg-[var(--muted)]/40" />
                </div>
                <div className="h-5 w-16 rounded-full bg-[var(--muted)]/40" />
              </div>
            ))}
          </div>
        ) : error ? (
          <div className="flex items-center justify-center py-16 text-sm text-[var(--destructive)]">
            {error}
          </div>
        ) : users.length === 0 ? (
          <div className="flex flex-col items-center justify-center px-6 py-16 text-center">
            <Users size={28} strokeWidth={1.5} className="text-[var(--muted-foreground)]" aria-hidden />
            <p className="mt-3 text-sm font-medium text-[var(--foreground)]">
              {t("No users yet")}
            </p>
            <p className="mt-1 text-sm text-[var(--muted-foreground)]">
              {t("Accounts you create will appear here.")}
            </p>
            <button
              type="button"
              onClick={() => setShowCreateDialog(true)}
              className={`mt-4 flex items-center gap-1.5 rounded-lg border border-[var(--border)] px-3 py-1.5 text-sm text-[var(--foreground)] transition-colors hover:bg-[var(--background)]/60 ${focusRing}`}
            >
              <UserPlus size={14} aria-hidden />
              {t("Add user")}
            </button>
          </div>
        ) : filteredUsers.length === 0 ? (
          <div className="flex flex-col items-center justify-center px-6 py-16 text-center">
            <Search size={28} strokeWidth={1.5} className="text-[var(--muted-foreground)]" aria-hidden />
            <p className="mt-3 text-sm font-medium text-[var(--foreground)]">
              {t("No users match “{{query}}”", { query: query.trim() })}
            </p>
            <button
              type="button"
              onClick={() => setQuery("")}
              className={`mt-4 rounded-lg border border-[var(--border)] px-3 py-1.5 text-sm text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)] hover:bg-[var(--background)]/60 ${focusRing}`}
            >
              {t("Clear search")}
            </button>
          </div>
        ) : (
          <div>
            <div className="group/row flex items-center gap-3 border-b border-[var(--border)] px-4 py-2.5">
              <input
                type="checkbox"
                checked={allFilteredSelected}
                disabled={selectableFilteredUsers.length === 0}
                onChange={toggleSelectAllFiltered}
                aria-label={t("Select displayed users")}
                className={`relative z-10 h-4 w-4 shrink-0 cursor-pointer rounded border-[var(--border)] accent-[var(--foreground)] transition-opacity disabled:cursor-not-allowed disabled:opacity-30 ${checkboxVisibility} ${focusRing}`}
              />
              <span className="text-xs font-medium uppercase tracking-wide text-[var(--muted-foreground)]">
                {t("Username")}
              </span>
              <span className="ml-auto hidden text-xs font-medium uppercase tracking-wide text-[var(--muted-foreground)] sm:block">
                {t("Joined")}
              </span>
              <span className="w-7 shrink-0" aria-hidden />
            </div>
            {filteredUsers.map((user) => {
              const isSelf = user.username === currentUser;
              const isAdmin = user.role === "admin";
              const name = displayNameOf(user);
              return (
                <div
                  key={user.username}
                  className="group/row relative flex items-center gap-3 border-t border-[var(--border)]/50 px-4 py-3 transition-colors first:border-t-0 hover:bg-[var(--background)]/50"
                >
                  <input
                    type="checkbox"
                    checked={selectedUsernameSet.has(user.username)}
                    disabled={isSelf}
                    onChange={() => toggleSelectedUsername(user.username)}
                    aria-label={t("Select {{username}}", { username: user.username })}
                    className={`relative z-10 h-4 w-4 shrink-0 cursor-pointer rounded border-[var(--border)] accent-[var(--foreground)] transition-opacity disabled:cursor-not-allowed disabled:opacity-30 ${checkboxVisibility} ${focusRing}`}
                  />
                  {/* The whole row is one link into the detail page; the
                      checkbox and ⋯ menu sit above it and stay clickable. */}
                  <Link
                    href={`/admin/users/${user.id}`}
                    aria-label={`${name} (${user.username})`}
                    className="absolute inset-0 rounded-lg focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--ring)]"
                  />
                  <div aria-hidden className="flex min-w-0 flex-1 items-center gap-3">
                    <UserAvatar
                      username={user.username}
                      displayName={user.display_name}
                      userId={user.id}
                      avatar={user.avatar}
                      role={user.role}
                      size={32}
                    />
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2">
                        <span className="truncate font-semibold text-[var(--foreground)]">
                          {name}
                        </span>
                        {isAdmin && (
                          <span className="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-xs font-medium text-amber-600 dark:text-amber-400">
                            <ShieldCheck size={11} strokeWidth={2} />
                            {t("Administrator")}
                          </span>
                        )}
                        {isSelf && (
                          <span className="shrink-0 text-xs font-normal text-[var(--muted-foreground)]">
                            {t("(you)")}
                          </span>
                        )}
                      </span>
                      {user.display_name?.trim() && (
                        <span className="block truncate text-xs text-[var(--muted-foreground)]">
                          {user.username}
                        </span>
                      )}
                    </span>
                    <span className="hidden shrink-0 text-xs text-[var(--muted-foreground)] sm:block">
                      {formatDate(user.created_at, lang)}
                    </span>
                  </div>
                  <UserActionMenu
                    label={t("More actions")}
                    items={[
                      {
                        key: "reset",
                        label: t("Reset password"),
                        icon: <KeyRound size={15} strokeWidth={1.7} aria-hidden />,
                        onSelect: () => setResetTarget(user),
                      },
                      {
                        key: "delete",
                        label: t("Delete"),
                        icon: <Trash2 size={15} strokeWidth={1.7} aria-hidden />,
                        danger: true,
                        disabled: isSelf,
                        onSelect: () => setDeleteTarget(user),
                      },
                    ]}
                  />
                </div>
              );
            })}
          </div>
        )}
      </div>

      <AddUserDialog
        open={showCreateDialog}
        onClose={() => setShowCreateDialog(false)}
        onCreated={() => void load()}
      />

      <ResetPasswordDialog
        open={resetTarget !== null}
        username={resetTarget?.username ?? ""}
        onClose={() => setResetTarget(null)}
        onSuccess={() => setResetTarget(null)}
      />

      <ConfirmDialog
        open={deleteTarget !== null}
        title={t("Delete user")}
        tone="danger"
        confirmLabel={t("Delete user")}
        busyLabel={t("Deleting…")}
        busy={deleteBusy}
        onConfirm={() => void handleSingleDelete()}
        onCancel={() => setDeleteTarget(null)}
      >
        <p>
          {t("This permanently removes the account and its assignments. This cannot be undone.")}
        </p>
      </ConfirmDialog>

      <ConfirmDialog
        open={showBatchDeleteConfirm}
        title={t("Delete users")}
        tone="danger"
        confirmLabel={t("Delete users")}
        busyLabel={t("Deleting…")}
        busy={batchDeleteBusy}
        onConfirm={() => void handleBatchDeleteConfirm()}
        onCancel={() => setShowBatchDeleteConfirm(false)}
      >
        <p>
          {t("This permanently removes {{count}} accounts and their assignments. This cannot be undone.", {
            count: selectedUsernames.length,
          })}
        </p>
        <ul className="mt-3 max-h-40 space-y-1 overflow-y-auto text-sm text-[var(--muted-foreground)]">
          {selectedUsernames.map((username) => (
            <li key={username} className="truncate">
              {username}
            </li>
          ))}
        </ul>
      </ConfirmDialog>

      {showImportDialog && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--overlay)] px-4"
          role="dialog"
          aria-modal="true"
          onClick={closeImportDialog}
        >
          <form
            onClick={(e) => e.stopPropagation()}
            onSubmit={handleImportSubmit}
            className="max-h-[85vh] w-full max-w-md overflow-y-auto rounded-2xl border border-[var(--border)] bg-[var(--card)] p-5 shadow-xl"
          >
            <div className="mb-4 flex items-center justify-between">
              <h2 className="text-base font-semibold text-[var(--foreground)]">
                {t("Import users")}
              </h2>
              <button
                type="button"
                onClick={closeImportDialog}
                disabled={importSubmitting}
                className="rounded-md p-1 text-[var(--muted-foreground)] hover:bg-[var(--background)] hover:text-[var(--foreground)] disabled:opacity-40"
                aria-label={t("Close")}
              >
                <X size={16} />
              </button>
            </div>

            <label className="mb-3 block text-xs text-[var(--muted-foreground)]">
              {t("CSV file")}
              <input
                type="file"
                accept=".csv,text/csv"
                onChange={(e) => {
                  setImportFile(e.target.files?.[0] ?? null);
                  setImportResult(null);
                  setImportError("");
                }}
                disabled={importSubmitting}
                autoFocus
                className="mt-1 w-full rounded-lg border border-[var(--border)] bg-transparent px-3 py-2 text-sm text-[var(--foreground)] outline-hidden focus:border-[var(--ring)]"
              />
            </label>

            <p className="mb-3 text-[11px] leading-relaxed text-[var(--muted-foreground)]">
              {t("Header: username,password. Only ordinary user accounts can be imported.")}
            </p>

            {importError && (
              <p className="mb-3 text-xs text-[var(--destructive)]">{importError}</p>
            )}

            {importResult && (
              <div className="mb-4">
                <p className="text-sm font-medium text-[var(--foreground)]">
                  {t("{{created}} created, {{failed}} failed", {
                    created: importResult.created_count,
                    failed: importResult.failed_count,
                  })}
                </p>
                <ul className="mt-2 max-h-44 space-y-1 overflow-y-auto text-xs text-[var(--muted-foreground)]">
                  {importResult.results.map((result) => (
                    <li
                      key={`${result.row}-${result.username}`}
                      className="flex items-start justify-between gap-3"
                    >
                      <span className="min-w-0 truncate">
                        {t("Row {{row}}", { row: result.row })} · {result.username}
                      </span>
                      <span
                        className={
                          result.ok
                            ? "shrink-0 text-emerald-600 dark:text-emerald-400"
                            : "shrink-0 text-[var(--destructive)]"
                        }
                      >
                        {result.ok ? t("Created") : result.error}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={closeImportDialog}
                disabled={importSubmitting}
                className="rounded-lg px-3 py-1.5 text-sm text-[var(--muted-foreground)] hover:text-[var(--foreground)] disabled:opacity-40"
              >
                {t("Close")}
              </button>
              <button
                type="submit"
                disabled={importSubmitting || !importFile}
                className="flex items-center gap-1.5 rounded-lg bg-[var(--foreground)] px-3 py-1.5 text-sm font-medium text-[var(--background)] hover:opacity-90 disabled:opacity-40"
              >
                <Upload size={14} />
                {importSubmitting ? t("Importing…") : t("Import")}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
