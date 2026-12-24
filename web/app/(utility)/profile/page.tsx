"use client";
// Modified by the Gradus project, 2026.

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ArrowLeft, Camera, Loader2, ShieldCheck } from "lucide-react";
import { useTranslation } from "react-i18next";

import { FeaturePage, PageHeader } from "@/components/layout/FeaturePage";
import { UserAvatar } from "@/components/UserAvatar";
import { OutlineButton, OutlineLink } from "@/components/settings/OutlineButton";
import { SettingRow } from "@/components/settings/shared";
import { AvatarDialog } from "@/features/profile/components/AvatarDialog";
import { PasswordDialog } from "@/features/profile/components/PasswordDialog";
import { DisplayNameInline } from "@/features/profile/components/DisplayNameInline";
import { fetchAuthStatus, patchAuthStatusCache } from "@/lib/auth";
import { getProfile, type ProfileInfo } from "@/lib/profile-api";
import { formatDate, type Language } from "@/lib/datetime";

export default function ProfilePage() {
  const router = useRouter();
  const { t, i18n } = useTranslation();
  const [profile, setProfile] = useState<ProfileInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [avatarOpen, setAvatarOpen] = useState(false);
  const [passwordOpen, setPasswordOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      const status = await fetchAuthStatus();
      if (cancelled) return;
      if (!status?.enabled) {
        router.replace("/");
        return;
      }
      if (!status.authenticated) {
        router.replace("/login");
        return;
      }
      try {
        const info = await getProfile();
        if (!cancelled) setProfile(info);
      } catch {
        if (!cancelled) setError(t("Failed to load profile"));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [router, t]);

  const handleAvatarChange = useCallback((marker: string) => {
    setProfile((previous) => (previous ? { ...previous, avatar: marker } : previous));
    // Refresh the cached auth status so the sidebar avatar updates too.
    patchAuthStatusCache({ avatar: marker });
    setNotice(t("Saved"));
  }, [t]);

  const handleDisplayNameSaved = useCallback((value: string | null) => {
    setProfile((previous) => (previous ? { ...previous, display_name: value } : previous));
    patchAuthStatusCache({ display_name: value });
    setNotice(t("Saved"));
  }, [t]);

  const handlePasswordSuccess = useCallback(() => {
    setProfile((previous) => (previous ? { ...previous, must_change_password: false } : previous));
    setPasswordOpen(false);
    setNotice(t("Password updated"));
  }, [t]);

  const isAdmin = profile?.role === "admin";
  const lang: Language = i18n.language?.startsWith("zh") ? "zh" : "en";
  const joinedDate = profile?.created_at ? new Date(profile.created_at) : null;
  const joined =
    joinedDate && !Number.isNaN(joinedDate.getTime())
      ? formatDate(joinedDate, lang)
      : null;

  return (
    <FeaturePage>
      <div className="max-w-[860px]">
        <Link
          href="/"
          className="mb-4 inline-flex items-center gap-1.5 rounded-md text-sm text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
        >
          <ArrowLeft size={16} aria-hidden />
          {t("Back")}
        </Link>
        <PageHeader title={t("My profile")} />

        {error && (
          <p role="alert" className="mb-4 text-sm text-[var(--destructive)]">
            {error}
          </p>
        )}
        {notice && (
          <p role="status" className="mb-4 text-sm text-[var(--success)]">
            {notice}
          </p>
        )}

        {loading ? (
          <div
            role="status"
            className="flex items-center gap-2 py-8 text-sm text-[var(--muted-foreground)]"
          >
            <Loader2 size={16} className="animate-spin" aria-hidden />
            {t("Loading...")}
          </div>
        ) : profile ? (
          <>
            {/* Header: the avatar itself is the change-avatar action, with a
                camera affordance on hover/focus; the display name is edited
                inline, with the login username beneath it. */}
            <div className="flex items-center gap-5 pb-6 pt-4">
              <button
                type="button"
                aria-label={t("Change avatar")}
                onClick={() => setAvatarOpen(true)}
                className="group relative shrink-0 rounded-full focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)]"
              >
                <UserAvatar
                  username={profile.username}
                  displayName={profile.display_name}
                  userId={profile.id}
                  avatar={profile.avatar}
                  role={profile.role}
                  size={72}
                  suppressTitle
                />
                <span
                  aria-hidden
                  className="absolute -right-1 -top-1 flex h-6 w-6 items-center justify-center rounded-full border border-[var(--border)] bg-[var(--card)] text-[var(--muted-foreground)] opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
                >
                  <Camera size={12} strokeWidth={1.8} />
                </span>
              </button>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2.5">
                  <DisplayNameInline
                    displayName={profile.display_name}
                    username={profile.username}
                    onSaved={handleDisplayNameSaved}
                  />
                  {isAdmin && (
                    <span className="inline-flex items-center gap-1 rounded-full bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] px-2 py-0.5 text-xs font-medium text-[var(--warning)]">
                      <ShieldCheck size={11} strokeWidth={2} aria-hidden />
                      {t("Administrator")}
                    </span>
                  )}
                </div>
                <p className="mt-1 text-sm text-[var(--muted-foreground)]">
                  {profile.username}
                </p>
              </div>
            </div>

            {profile.must_change_password && profile.can_change_password && (
              <p className="pb-4 text-sm text-[var(--warning)]">
                {t(
                  "You are still using the password an administrator gave you. Please set your own below.",
                )}
              </p>
            )}

            <div className="border-t border-[color-mix(in_srgb,var(--border)_60%,transparent)]">
              {profile.can_change_password && (
                <SettingRow
                  title={t("Password")}
                  control={
                    <div className="flex items-center gap-3">
                      <span
                        aria-hidden
                        className="text-sm tracking-widest text-[var(--muted-foreground)]"
                      >
                        ••••••••
                      </span>
                      <OutlineButton
                        size="md"
                        aria-label={t("Change password")}
                        onClick={() => {
                          setNotice(null);
                          setPasswordOpen(true);
                        }}
                      >
                        {t("settings.profile.changeAction")}
                      </OutlineButton>
                    </div>
                  }
                />
              )}
              {joined && (
                <SettingRow
                  title={t("Joined")}
                  control={
                    <span className="text-sm text-[var(--muted-foreground)]">
                      {joined}
                    </span>
                  }
                />
              )}
            </div>

            <AvatarDialog
              open={avatarOpen}
              onClose={() => setAvatarOpen(false)}
              avatar={profile.avatar}
              username={profile.username}
              onAvatarChange={handleAvatarChange}
            />
            <PasswordDialog
              open={passwordOpen}
              onClose={() => setPasswordOpen(false)}
              onSuccess={handlePasswordSuccess}
            />
          </>
        ) : null}
      </div>
    </FeaturePage>
  );
}
