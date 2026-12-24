// MIT-licensed project file (not derived from DeepTutor sources).
"use client";

import type { AnchorHTMLAttributes, ButtonHTMLAttributes, ReactNode } from "react";
import Link from "next/link";
import { Loader2, Trash2 } from "lucide-react";

/**
 * The bordered, transparent action button the settings rows use
 * (restore, change avatar, update password). One home for the class string
 * that used to be copied across every section. `busy` swaps the leading icon
 * for a spinner and disables the control, matching the rows' pending state.
 */
const outlineBase =
  "inline-flex shrink-0 items-center rounded-lg border border-[var(--border)] font-medium text-[var(--foreground)] transition-colors hover:bg-[var(--muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:opacity-50";

const SIZES = {
  sm: "gap-1.5 px-2.5 py-1.5 text-xs",
  md: "gap-1.5 px-3 py-1.5 text-sm",
} as const;

export interface OutlineButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement> {
  busy?: boolean;
  icon?: ReactNode;
  /** sm: archive-row actions; md: form actions (profile). */
  size?: "sm" | "md";
}

export function OutlineButton({
  busy = false,
  icon,
  size = "sm",
  className = "",
  disabled,
  children,
  type = "button",
  ...props
}: OutlineButtonProps) {
  return (
    <button
      type={type}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`${outlineBase} ${SIZES[size]} ${className}`}
      {...props}
    >
      {busy ? (
        <Loader2 size={size === "sm" ? 13 : 14} className="animate-spin" aria-hidden />
      ) : (
        icon
      )}
      {children}
    </button>
  );
}

/** The same bordered action as a link (Manage, Add MCP service). */
export interface OutlineLinkProps
  extends AnchorHTMLAttributes<HTMLAnchorElement> {
  href: string;
  icon?: ReactNode;
  size?: "sm" | "md";
}

export function OutlineLink({
  href,
  icon,
  size = "sm",
  className = "",
  children,
  ...props
}: OutlineLinkProps) {
  return (
    <Link
      href={href}
      className={`${outlineBase} ${SIZES[size]} ${className}`}
      {...props}
    >
      {icon}
      {children}
    </Link>
  );
}

/**
 * The destructive icon button on archive rows: a trash glyph that
 * becomes a spinner while the delete runs. One home for the class string and
 * the pending-state swap. The caller supplies the interpolated,
 * translated aria-label.
 */
export interface DeleteIconButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement> {
  busy?: boolean;
  label: string;
}

export function DeleteIconButton({
  busy = false,
  label,
  disabled,
  className = "",
  type = "button",
  ...props
}: DeleteIconButtonProps) {
  return (
    <button
      type={type}
      aria-label={label}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`shrink-0 rounded-lg p-2 text-[var(--muted-foreground)] transition-colors hover:bg-[color-mix(in_srgb,var(--destructive)_10%,transparent)] hover:text-[var(--destructive)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--ring)] disabled:opacity-50 ${className}`}
      {...props}
    >
      {busy ? (
        <Loader2 size={15} className="animate-spin" aria-hidden />
      ) : (
        <Trash2 size={15} aria-hidden />
      )}
    </button>
  );
}

export default OutlineButton;
