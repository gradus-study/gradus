"use client";
// Modified by the Gradus project, 2026.
// SPDX-License-Identifier: Apache-2.0
// Derived from DeepTutor: web/app/(utility)/profile/page.tsx.

import { createElement, useCallback, useRef, useState } from "react";
import { ImageUp, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import Modal from "@/components/common/Modal";
import { OutlineButton } from "@/components/settings/OutlineButton";
import {
  AVATAR_COLOR_NAMES,
  AVATAR_COLORS,
  AVATAR_ICON_NAMES,
  AVATAR_ICONS,
  fallbackAvatarFor,
} from "@/components/UserAvatar";
import { parseAvatarMarker } from "@/lib/avatar";
import {
  cropAvatarToSquareBlob,
  MAX_AVATAR_SOURCE_BYTES,
} from "@/lib/avatar-crop";
import {
  removeAvatarImage,
  setAvatarMarker,
  uploadAvatarImage,
} from "@/lib/profile-api";
import { profileErrorText } from "@/lib/profile-errors";

/**
 * The change-avatar dialog: the upload / icon / colour
 * pickers that used to be an always-visible section on the profile page now
 * live behind the avatar button. Selecting a marker applies it immediately
 * and reports it to the parent; the dialog stays open for further tweaks.
 */
export function AvatarDialog({
  open,
  onClose,
  avatar,
  username,
  onAvatarChange,
}: {
  open: boolean;
  onClose: () => void;
  avatar: string | undefined;
  username: string;
  onAvatarChange: (marker: string) => void;
}) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const descriptor = parseAvatarMarker(avatar);
  const hasImage = descriptor.kind === "image";
  const fallback = fallbackAvatarFor(username);
  const selectedIcon =
    descriptor.kind === "icon" ? descriptor.icon : hasImage ? null : fallback.icon;
  const selectedColor =
    descriptor.kind === "icon" ? descriptor.color : hasImage ? null : fallback.color;

  const applyMarker = useCallback(
    async (marker: string) => {
      setBusy(true);
      setError(null);
      try {
        const saved = await setAvatarMarker(marker);
        onAvatarChange(saved);
      } catch (reason) {
        setError(profileErrorText(t, reason, "Something went wrong."));
      } finally {
        setBusy(false);
      }
    },
    [onAvatarChange, t],
  );

  const handleUpload = useCallback(
    async (file: File) => {
      setBusy(true);
      setError(null);
      try {
        if (file.size > MAX_AVATAR_SOURCE_BYTES) {
          setError(t("Image is too large"));
          return;
        }
        const blob = await cropAvatarToSquareBlob(file);
        const marker = await uploadAvatarImage(blob);
        onAvatarChange(marker);
      } catch (reason) {
        setError(profileErrorText(t, reason, "Something went wrong."));
      } finally {
        setBusy(false);
        if (fileInputRef.current) fileInputRef.current.value = "";
      }
    },
    [onAvatarChange, t],
  );

  const handleRemove = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      await removeAvatarImage();
      onAvatarChange("");
    } catch (reason) {
      setError(profileErrorText(t, reason, "Something went wrong."));
    } finally {
      setBusy(false);
    }
  }, [onAvatarChange, t]);

  return (
    <Modal isOpen={open} onClose={onClose} title={t("Avatar")} width="md">
      <div className="grid gap-5 p-5">
        {error && (
          <p role="alert" className="text-sm text-[var(--destructive)]">
            {error}
          </p>
        )}
        <div className="flex flex-wrap items-center gap-2.5">
          <input
            ref={fileInputRef}
            type="file"
            accept="image/png,image/jpeg,image/webp"
            className="hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void handleUpload(file);
            }}
          />
          <OutlineButton
            size="md"
            disabled={busy}
            icon={<ImageUp size={14} aria-hidden />}
            onClick={() => fileInputRef.current?.click()}
          >
            {t("Upload image")}
          </OutlineButton>
          {hasImage && (
            <OutlineButton
              size="md"
              disabled={busy}
              icon={<Trash2 size={14} aria-hidden />}
              onClick={() => void handleRemove()}
            >
              {t("Remove photo")}
            </OutlineButton>
          )}
        </div>

        <div>
          <p className="mb-2 text-xs font-medium uppercase tracking-wider text-[var(--muted-foreground)]">
            {t("Or pick an icon")}
          </p>
          <div className="flex flex-wrap gap-2">
            {AVATAR_ICON_NAMES.map((name) => {
              const active = !hasImage && name === selectedIcon;
              const color = selectedColor ?? fallback.color;
              return (
                <button
                  key={name}
                  type="button"
                  onClick={() => void applyMarker(`icon:${name}:${color}`)}
                  disabled={busy}
                  aria-label={name}
                  aria-pressed={active}
                  className={`flex h-10 w-10 items-center justify-center rounded-full text-white transition-all disabled:opacity-50 ${
                    active
                      ? "ring-2 ring-[var(--foreground)] ring-offset-2 ring-offset-[var(--card)]"
                      : "opacity-75 hover:opacity-100"
                  }`}
                  style={{ backgroundColor: AVATAR_COLORS[color] }}
                >
                  {createElement(AVATAR_ICONS[name], { size: 18, strokeWidth: 1.8 })}
                </button>
              );
            })}
          </div>
          <p className="mb-2 mt-4 text-xs font-medium uppercase tracking-wider text-[var(--muted-foreground)]">
            {t("Color")}
          </p>
          <div className="flex flex-wrap gap-2">
            {AVATAR_COLOR_NAMES.map((name) => {
              const active = !hasImage && name === selectedColor;
              const icon = selectedIcon ?? fallback.icon;
              return (
                <button
                  key={name}
                  type="button"
                  onClick={() => void applyMarker(`icon:${icon}:${name}`)}
                  disabled={busy}
                  aria-label={name}
                  aria-pressed={active}
                  className={`h-7 w-7 rounded-full transition-all disabled:opacity-50 ${
                    active
                      ? "ring-2 ring-[var(--foreground)] ring-offset-2 ring-offset-[var(--card)]"
                      : "opacity-75 hover:opacity-100"
                  }`}
                  style={{ backgroundColor: AVATAR_COLORS[name] }}
                />
              );
            })}
          </div>
        </div>

        <div className="flex justify-end">
          <OutlineButton size="md" disabled={busy} onClick={onClose}>
            {t("Close")}
          </OutlineButton>
        </div>
      </div>
    </Modal>
  );
}

export default AvatarDialog;
